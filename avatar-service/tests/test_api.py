import io
import time
import wave
from pathlib import Path

from fastapi.testclient import TestClient


def _settings(tmp_path: Path, **overrides):
    from avatar_service.config import Settings

    values = {
        "api_key": "test-secret",
        "data_dir": tmp_path / "data",
        "backend": "fake",
        "max_image_bytes": 1024,
        "max_audio_bytes": 64 * 1024,
        "max_duration_seconds": 15,
        "job_timeout_seconds": 5,
        "poll_interval_seconds": 0.01,
    }
    values.update(overrides)
    return Settings(**values)


def _auth():
    return {"Authorization": "Bearer test-secret"}


def _wav(seconds: float = 1.0) -> bytes:
    target = io.BytesIO()
    with wave.open(target, "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16_000)
        output.writeframes(b"\0\0" * int(16_000 * seconds))
    return target.getvalue()


def _create(client: TestClient, **kwargs):
    data = {
        "generation_id": kwargs.pop("generation_id", "11111111-1111-4111-8111-111111111111"),
        "prompt": kwargs.pop("prompt", "A person is speaking naturally"),
        "resolution": kwargs.pop("resolution", "480p"),
        "aspect_ratio": kwargs.pop("aspect_ratio", "16:9"),
    }
    data.update(kwargs.pop("data", {}))
    return client.post(
        "/v1/generations",
        headers={**_auth(), **kwargs.pop("headers", {})},
        data=data,
        files={
            "image": (
                "portrait.png",
                kwargs.pop("image", b"\x89PNG\r\n\x1a\nimage"),
                "image/png",
            ),
            "audio": ("voice.wav", kwargs.pop("audio", _wav()), "audio/wav"),
        },
        **kwargs,
    )


def test_all_routes_require_constant_time_bearer_auth(tmp_path, monkeypatch):
    from avatar_service import auth
    from avatar_service.app import create_app

    calls = []
    original = auth.hmac.compare_digest

    def observed(left, right):
        calls.append((left, right))
        return original(left, right)

    monkeypatch.setattr(auth.hmac, "compare_digest", observed)
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        for path in ("/health", "/ready", "/metrics"):
            assert client.get(path).status_code == 401
            assert client.get(path, headers=_auth()).status_code == 200
        assert client.get("/ready", headers=_auth()).json()["model_loaded"] is False

    assert len(calls) >= 6


def test_create_is_idempotent_async_and_serves_private_result(tmp_path):
    from avatar_service.app import create_app

    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        first = _create(client, headers={"Idempotency-Key": "stable"})
        replay = _create(client, headers={"Idempotency-Key": "stable"})
        conflict = _create(
            client,
            generation_id="22222222-2222-4222-8222-222222222222",
            prompt="Different",
            headers={"Idempotency-Key": "stable"},
        )
        assert first.status_code == replay.status_code == 202
        assert first.json()["id"] == replay.json()["id"]
        assert conflict.status_code == 409

        job_id = first.json()["id"]
        status = first.json()
        for _ in range(100):
            status = client.get(f"/v1/generations/{job_id}", headers=_auth()).json()
            if status["status"] in {"completed", "failed"}:
                break
            time.sleep(0.01)
        assert status["status"] == "completed"
        assert "output_path" not in status
        video = client.get(f"/v1/generations/{job_id}/video", headers=_auth())
        assert video.status_code == 200
        assert video.headers["content-type"] == "video/mp4"
        assert video.content.startswith(b"fake-mp4")

    output = tmp_path / "data" / "outputs" / f"{job_id}.mp4"
    assert output.stat().st_mode & 0o077 == 0


def test_rejects_options_bounded_uploads_and_invalid_normalized_audio(tmp_path):
    from avatar_service.app import create_app

    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        assert _create(client, aspect_ratio="1:1").status_code == 422
        assert _create(client, data={"seed": "42"}).status_code == 422
        too_large = _create(client, image=b"x" * 1025)
        assert too_large.status_code == 413
        assert too_large.json()["detail"]["code"] == "AVATAR_IMAGE_TOO_LARGE"
        invalid_audio = _create(client, audio=b"not-wav")
        assert invalid_audio.status_code == 422


def test_cancel_is_durable_and_video_endpoint_remains_authenticated(tmp_path):
    from avatar_service.app import create_app
    from avatar_service.backend import FakeBackend

    app = create_app(_settings(tmp_path), backend=FakeBackend(delay_seconds=1))
    with TestClient(app) as client:
        created = _create(client)
        job_id = created.json()["id"]
        cancelled = client.post(f"/v1/generations/{job_id}/cancel", headers=_auth())
        assert cancelled.status_code in {200, 202}
        for _ in range(100):
            status = client.get(f"/v1/generations/{job_id}", headers=_auth()).json()
            if status["status"] == "cancelled":
                break
            time.sleep(0.01)
        assert status["status"] == "cancelled"
        assert client.get(f"/v1/generations/{job_id}/video").status_code == 401


def test_unauthenticated_large_post_is_rejected_before_body_buffering(tmp_path):
    from avatar_service.app import create_app

    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        response = client.post(
            "/v1/generations",
            content=b"x" * (200 * 1024),
            headers={"Content-Type": "application/octet-stream"},
        )

    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "AVATAR_JOB_FORBIDDEN"


def test_shutdown_cancels_inflight_fake_job_without_waiting_for_job_timeout(tmp_path):
    from avatar_service.app import create_app
    from avatar_service.backend import FakeBackend

    app = create_app(
        _settings(tmp_path, job_timeout_seconds=3),
        backend=FakeBackend(delay_seconds=30),
    )
    started = time.monotonic()
    with TestClient(app) as client:
        assert _create(client).status_code == 202
        time.sleep(0.02)
    elapsed = time.monotonic() - started

    assert elapsed < 0.75


def test_service_capacity_is_reserved_atomically_before_queueing(tmp_path):
    from avatar_service.app import create_app
    from avatar_service.backend import FakeBackend

    app = create_app(
        _settings(tmp_path, max_active_jobs=1),
        backend=FakeBackend(delay_seconds=1),
    )
    with TestClient(app) as client:
        first = _create(client)
        second = _create(
            client,
            generation_id="22222222-2222-4222-8222-222222222222",
            headers={"Idempotency-Key": "second"},
        )

    assert first.status_code == 202
    assert second.status_code == 429
    assert second.json()["detail"]["code"] == "AVATAR_QUOTA_EXCEEDED"


def test_staging_install_failure_marks_job_failed_instead_of_leaving_it_queued(
    tmp_path, monkeypatch
):
    from avatar_service.app import create_app

    app = create_app(_settings(tmp_path))
    original = Path.rename

    def fail_staging(path: Path, target: Path):
        if path.name.startswith(".staging-"):
            raise OSError("private path token=must-not-leak")
        return original(path, target)

    monkeypatch.setattr(Path, "rename", fail_staging)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = _create(client)

    assert response.status_code == 503
    jobs = app.state.store.list_jobs()
    assert len(jobs) == 1
    assert jobs[0]["status"] == "failed"
    assert jobs[0]["error_code"] == "AVATAR_STORAGE_FAILED"

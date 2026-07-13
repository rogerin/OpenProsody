import subprocess
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
from fastapi.testclient import TestClient

from myvoice.config import Settings


class _NoopQueue:
    def __init__(self) -> None:
        self.submitted = []

    def start(self):
        return []

    def submit(self, generation_id):
        self.submitted.append(generation_id)

    def shutdown(self):
        return None


class _Adapter:
    available = False
    model = "disabled"


def _settings(tmp_path, **overrides):
    settings = Settings(
        project_dir=tmp_path,
        data_dir=tmp_path / "data",
        deepseek_api_key=None,
        device="cpu",
        avatar_video_enabled=True,
        avatar_mock_delay_seconds=0,
        avatar_poll_interval_seconds=0.01,
        avatar_job_timeout_seconds=5,
    )
    return replace(settings, **overrides)


def _media(tmp_path):
    image = tmp_path / "source.png"
    audio = tmp_path / "source.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=blue:s=256x256",
            "-frames:v",
            "1",
            "-y",
            str(image),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=16000",
            "-t",
            "1.1",
            "-ac",
            "1",
            "-y",
            str(audio),
        ],
        check=True,
        capture_output=True,
    )
    return image.read_bytes(), audio.read_bytes()


def _create(client, image, audio, **kwargs):
    data = {
        "consent": "true",
        "prompt": "Movimento natural",
        "resolution": "720p",
        "aspect_ratio": "1:1",
        **kwargs.pop("data", {}),
    }
    return client.post(
        "/api/avatar-generations",
        data=data,
        files={
            "image": ("portrait.png", image, "image/png"),
            "audio": ("voice.wav", audio, "audio/wav"),
        },
        **kwargs,
    )


def _app(
    tmp_path,
    *,
    settings=None,
    avatar_queue=None,
    avatar_provider=None,
    avatar_clock=None,
    avatar_cleanup_interval_seconds=60,
):
    from myvoice.api import create_app

    return create_app(
        settings=settings or _settings(tmp_path),
        regional_adapter=_Adapter(),
        synthesis_queue=_NoopQueue(),
        avatar_queue=avatar_queue,
        avatar_provider=avatar_provider,
        avatar_clock=avatar_clock,
        avatar_cleanup_interval_seconds=avatar_cleanup_interval_seconds,
    )


def test_disabled_feature_has_no_routes_or_avatar_directories_and_reports_capability(tmp_path):
    app = _app(tmp_path, settings=_settings(tmp_path, avatar_video_enabled=False))

    with TestClient(app) as client:
        missing = client.get("/api/avatar-generations")
        capability = client.get("/api/capabilities").json()["avatar_video"]

    assert missing.status_code == 404
    assert capability["enabled"] is False
    assert not (tmp_path / "data" / "avatar").exists()


def test_enabled_capabilities_and_local_access_gate_do_not_trust_forwarded_headers(tmp_path):
    queue = _NoopQueue()
    app = _app(tmp_path, avatar_queue=queue)

    with TestClient(app, client=("203.0.113.10", 50000)) as client:
        response = client.get("/api/avatar-generations", headers={"X-Forwarded-For": "127.0.0.1"})
    with TestClient(app) as client:
        capability = client.get("/api/capabilities").json()["avatar_video"]

    assert response.status_code == 403
    assert response.json()["detail"]["code"] == "AVATAR_JOB_FORBIDDEN"
    assert capability == {
        "enabled": True,
        "provider": "mock",
        "mock": True,
        "access_mode": "local",
        "options": {
            "resolutions": ["480p", "720p"],
            "aspect_ratios": ["1:1", "9:16", "16:9"],
            "seed_supported": True,
        },
        "limits": {
            "max_image_bytes": 10 * 1024 * 1024,
            "max_audio_bytes": 25 * 1024 * 1024,
            "max_duration_seconds": 15,
            "max_active_jobs": 5,
        },
    }


def test_local_gate_rejects_public_host_even_when_network_peer_is_loopback(tmp_path):
    settings = _settings(
        tmp_path,
        trusted_hosts=("public.example", "localhost", "testserver"),
    )
    app = _app(tmp_path, settings=settings, avatar_queue=_NoopQueue())

    with TestClient(app) as client:
        proxied_public = client.get("/api/avatar-generations", headers={"Host": "public.example"})
        local = client.get("/api/avatar-generations", headers={"Host": "localhost"})

    assert proxied_public.status_code == 403
    assert proxied_public.json()["detail"]["code"] == "AVATAR_JOB_FORBIDDEN"
    assert local.status_code == 200


def test_create_validates_consent_multipart_and_returns_202_without_private_fields(tmp_path):
    image, audio = _media(tmp_path)
    queue = _NoopQueue()
    app = _app(tmp_path, avatar_queue=queue)

    with TestClient(app) as client:
        refused = _create(client, image, audio, data={"consent": "false"})
        missing_audio = client.post(
            "/api/avatar-generations",
            data={"consent": "true"},
            files={"image": ("portrait.png", image, "image/png")},
        )
        invalid = _create(client, b"not-an-image", audio)
        created = _create(client, image, audio)

    assert refused.status_code == 400
    assert refused.json()["detail"]["code"] == "AVATAR_CONSENT_REQUIRED"
    assert missing_audio.status_code == 422
    assert missing_audio.json()["detail"]["code"] == "AVATAR_REQUEST_INVALID"
    assert invalid.status_code == 422
    assert invalid.json()["detail"]["code"] == "AVATAR_IMAGE_INVALID"
    assert created.status_code == 202
    payload = created.json()
    assert payload["status"] == "queued"
    assert queue.submitted == [payload["id"]]
    assert not {
        "image_path",
        "audio_path",
        "output_path",
        "image_sha256",
        "audio_sha256",
        "provider_job_id",
        "settings_json",
        "request_fingerprint",
    }.intersection(payload)


def test_idempotency_replays_same_request_and_conflicts_for_different_fingerprint(tmp_path):
    image, audio = _media(tmp_path)
    queue = _NoopQueue()
    app = _app(tmp_path, avatar_queue=queue)

    with TestClient(app) as client:
        first = _create(client, image, audio, headers={"Idempotency-Key": "stable"})
        replay = _create(client, image, audio, headers={"Idempotency-Key": "stable"})
        conflict = _create(
            client,
            image,
            audio,
            data={"prompt": "Outro movimento"},
            headers={"Idempotency-Key": "stable"},
        )

    assert replay.status_code == 202
    assert replay.json()["id"] == first.json()["id"]
    assert queue.submitted == [first.json()["id"]]
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "AVATAR_IDEMPOTENCY_CONFLICT"


def test_active_limit_list_detail_logs_video_cancel_retry_delete_and_path_safety(tmp_path):
    image, audio = _media(tmp_path)
    queue = _NoopQueue()
    app = _app(
        tmp_path,
        settings=_settings(tmp_path, avatar_max_active_jobs=1),
        avatar_queue=queue,
    )

    with TestClient(app) as client:
        created = _create(client, image, audio).json()
        limited = _create(client, image, audio)
        listing = client.get("/api/avatar-generations").json()
        detail = client.get(f"/api/avatar-generations/{created['id']}").json()
        logs = client.get(f"/api/avatar-generations/{created['id']}/logs").json()
        pending_video = client.get(f"/api/avatar-generations/{created['id']}/video")
        cancelled = client.post(f"/api/avatar-generations/{created['id']}/cancel").json()
        retry = client.post(f"/api/avatar-generations/{created['id']}/retry").json()

        assert limited.status_code == 429
        assert listing == [detail]
        assert logs[0]["status"] == "queued"
        assert pending_video.status_code == 409
        assert cancelled["status"] == "cancelled"
        assert retry["retry_of_id"] == created["id"]

        app.state.avatar_store.request_cancellation(retry["id"])
        external = tmp_path / "must-survive.mp4"
        external.write_bytes(b"private")
        with app.state.avatar_store._connect() as connection:
            connection.execute(
                "UPDATE avatar_generations SET output_path = ? WHERE id = ?",
                (str(external), created["id"]),
            )
        deleted = client.delete(f"/api/avatar-generations/{created['id']}")

    assert deleted.status_code == 204
    assert external.read_bytes() == b"private"


def test_real_mock_lifecycle_reaches_completed_mp4_and_serves_video(tmp_path):
    image, audio = _media(tmp_path)
    app = _app(tmp_path)

    with TestClient(app) as client:
        created = _create(client, image, audio)
        assert created.status_code == 202
        generation_id = created.json()["id"]
        result = created.json()
        for _ in range(100):
            result = client.get(f"/api/avatar-generations/{generation_id}").json()
            if result["status"] in {"completed", "failed"}:
                break
            time.sleep(0.02)
        video = client.get(f"/api/avatar-generations/{generation_id}/video")

    assert result["status"] == "completed", result
    assert result["video_url"].endswith("/video")
    assert video.status_code == 200
    assert video.headers["content-type"] == "video/mp4"
    assert len(video.content) > 0


def test_retry_queue_failure_is_persisted_and_returned_as_a_typed_error(tmp_path):
    image, audio = _media(tmp_path)

    class FailsOnRetry(_NoopQueue):
        def submit(self, generation_id):
            if self.submitted:
                raise RuntimeError("token=must-not-leak")
            super().submit(generation_id)

    queue = FailsOnRetry()
    app = _app(tmp_path, avatar_queue=queue)
    with TestClient(app) as client:
        created = _create(client, image, audio).json()
        client.post(f"/api/avatar-generations/{created['id']}/cancel")
        retry = client.post(f"/api/avatar-generations/{created['id']}/retry")

    assert retry.status_code == 503
    assert retry.json()["detail"] == {
        "code": "AVATAR_QUEUE_UNAVAILABLE",
        "message": "A fila de avatar está indisponível.",
    }
    jobs = app.state.avatar_store.list()
    retried = next(job for job in jobs if job["retry_of_id"] == created["id"])
    assert retried["status"] == "failed"
    assert "must-not-leak" not in str(retried) + str(
        app.state.avatar_store.list_events(retried["id"])
    )


def test_completed_generation_retries_failed_lazy_cleanup_without_touching_external_assets(
    tmp_path, monkeypatch
):
    image, audio = _media(tmp_path)

    class Clock:
        value = datetime(2026, 1, 1, tzinfo=UTC)

        def __call__(self):
            return self.value

    clock = Clock()
    queue = _NoopQueue()
    app = _app(tmp_path, avatar_queue=queue, avatar_clock=clock)
    with TestClient(app) as client:
        created = _create(client, image, audio).json()
        generation_id = created["id"]
        app.state.avatar_store.claim(generation_id)
        output = app.state.settings.avatar_outputs_dir / f"{generation_id}.mp4"
        output.write_bytes(b"video")
        app.state.avatar_store.transition(
            generation_id,
            status="completed",
            progress=100,
            output_path=str(output),
            output_mime_type="video/mp4",
            output_size_bytes=5,
        )
        stored = app.state.avatar_store.get(generation_id)
        image_path = __import__("pathlib").Path(stored["image_path"])
        external = tmp_path / "external.mp4"
        external.write_bytes(b"keep")

        original_rmtree = __import__("shutil").rmtree

        def fail_private_cleanup(path, *args, **kwargs):
            if __import__("pathlib").Path(path) == image_path.parent:
                raise PermissionError("simulated")
            return original_rmtree(path, *args, **kwargs)

        monkeypatch.setattr("myvoice.avatar.service.shutil.rmtree", fail_private_cleanup)
        clock.value += timedelta(days=8)
        detail = client.get(f"/api/avatar-generations/{generation_id}")
        listing = client.get("/api/avatar-generations")
        video = client.get(f"/api/avatar-generations/{generation_id}/video")

        failed_cleanup = app.state.avatar_store.get(generation_id)
        failed_events = app.state.avatar_store.list_events(generation_id)
        failed_input_exists = image_path.exists()
        monkeypatch.setattr("myvoice.avatar.service.shutil.rmtree", original_rmtree)
        cleaned = app.state.avatar_service.cleanup_due()

    assert detail.json()["status"] == "expired"
    assert listing.json()[0]["status"] == "expired"
    assert video.status_code == 410
    assert video.json()["detail"]["code"] == "AVATAR_JOB_EXPIRED"
    assert failed_cleanup["cleanup_completed_at"] is None
    assert failed_input_exists is True
    assert failed_events[-1]["level"] == "error"
    assert failed_events[-1]["stage"] == "cleanup"
    assert cleaned == 1
    assert not image_path.exists()
    assert not output.exists()
    assert external.read_bytes() == b"keep"
    assert app.state.avatar_store.get(generation_id)["cleanup_completed_at"] is not None


def test_avatar_body_limit_rejects_declared_and_chunked_oversize_before_multipart(tmp_path):
    settings = _settings(
        tmp_path,
        avatar_max_image_bytes=100,
        avatar_max_audio_bytes=100,
    )
    app = _app(tmp_path, settings=settings, avatar_queue=_NoopQueue())

    with TestClient(app) as client:
        declared = client.post(
            "/api/avatar-generations",
            content=b"",
            headers={"Content-Length": "999999", "Content-Type": "multipart/form-data"},
        )

    async def chunked_request():
        async def chunks():
            yield (
                b'--test\r\nContent-Disposition: form-data; name="image"; '
                b'filename="x.bin"\r\nContent-Type: application/octet-stream\r\n\r\n'
                + b"x"
                * 40_000
            )
            yield b"y" * 40_000

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.post(
                "/api/avatar-generations",
                content=chunks(),
                headers={"Content-Type": "multipart/form-data; boundary=test"},
            )

    chunked = __import__("asyncio").run(chunked_request())

    for response in (declared, chunked):
        assert response.status_code == 413, (declared.status_code, chunked.status_code)
        assert response.json()["detail"]["code"] == "AVATAR_UPLOAD_TOO_LARGE"
    assert app.state.avatar_store.list() == []
    assert list(settings.avatar_inputs_dir.iterdir()) == []


def test_periodic_janitor_expires_due_jobs_without_a_read_request(tmp_path):
    image, audio = _media(tmp_path)

    class Clock:
        value = datetime(2026, 1, 1, tzinfo=UTC)

        def __call__(self):
            return self.value

    clock = Clock()
    app = _app(
        tmp_path,
        avatar_queue=_NoopQueue(),
        avatar_clock=clock,
        avatar_cleanup_interval_seconds=0.01,
    )
    with TestClient(app) as client:
        generation_id = _create(client, image, audio).json()["id"]
        app.state.avatar_store.claim(generation_id)
        output = app.state.settings.avatar_outputs_dir / f"{generation_id}.mp4"
        output.write_bytes(b"video")
        app.state.avatar_store.transition(
            generation_id,
            status="completed",
            progress=100,
            output_path=str(output),
        )
        clock.value += timedelta(days=8)

        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            if app.state.avatar_store.get(generation_id)["status"] == "expired":
                break
            time.sleep(0.01)

        stored = app.state.avatar_store.get(generation_id)

    assert stored["status"] == "expired"
    assert stored["cleanup_completed_at"] is not None
    assert not output.exists()


def test_janitor_recovers_after_failure_without_leaking_error_or_blocking_shutdown(
    caplog,
):
    from myvoice.api import _run_avatar_cleanup

    class FlakyService:
        calls = 0

        def cleanup_due(self):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("token=must-not-leak")

    async def exercise():
        service = FlakyService()
        stop = __import__("asyncio").Event()
        task = __import__("asyncio").create_task(_run_avatar_cleanup(service, stop, 0.001))
        deadline = __import__("asyncio").get_running_loop().time() + 1
        while service.calls < 2 and __import__("asyncio").get_running_loop().time() < deadline:
            await __import__("asyncio").sleep(0.005)
        stop.set()
        await task
        return service.calls

    calls = __import__("asyncio").run(exercise())

    assert calls >= 2
    assert "must-not-leak" not in caplog.text
    assert "falhou" in caplog.text.lower()


def test_initial_janitor_failure_does_not_abort_startup_and_is_retried(tmp_path, caplog):
    app = _app(tmp_path, avatar_cleanup_interval_seconds=0.001)
    calls = 0
    original = app.state.avatar_service.cleanup_due

    def flaky_cleanup():
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("token=initial-must-not-leak")
        return original()

    app.state.avatar_service.cleanup_due = flaky_cleanup

    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        deadline = time.monotonic() + 1
        while calls < 2 and time.monotonic() < deadline:
            time.sleep(0.005)

    assert calls >= 2
    assert "initial-must-not-leak" not in caplog.text


def test_lifespan_shutdown_releases_every_resource_after_independent_failures(tmp_path):
    from myvoice.api import create_app
    from myvoice.avatar.mock_provider import MockAvatarProvider
    from myvoice.lock import LocalProcessLock

    calls: list[str] = []

    class FailingQueue(_NoopQueue):
        def __init__(self, name: str, *, fail: bool = False):
            super().__init__()
            self.name = name
            self.fail = fail

        def shutdown(self):
            calls.append(self.name)
            if self.fail:
                raise RuntimeError(f"token={self.name}")

    class FailingProvider(MockAvatarProvider):
        async def aclose(self):
            calls.append("provider")
            raise RuntimeError("token=provider")

    app = create_app(
        settings=_settings(tmp_path),
        regional_adapter=_Adapter(),
        synthesis_queue=FailingQueue("synthesis", fail=True),
        avatar_queue=FailingQueue("avatar", fail=True),
        avatar_provider=FailingProvider(delay_seconds=0),
    )

    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200

    assert calls == ["avatar", "provider", "synthesis"]
    lock = LocalProcessLock(app.state.settings.data_dir / ".worker.lock")
    lock.acquire()
    lock.release()


def test_idempotent_replay_expires_due_completed_job_instead_of_returning_stale_video(tmp_path):
    image, audio = _media(tmp_path)

    class Clock:
        value = datetime(2026, 1, 1, tzinfo=UTC)

        def __call__(self):
            return self.value

    clock = Clock()
    queue = _NoopQueue()
    app = _app(tmp_path, avatar_queue=queue, avatar_clock=clock)
    with TestClient(app) as client:
        first = _create(
            client, image, audio, headers={"Idempotency-Key": "expiring-request"}
        ).json()
        generation_id = first["id"]
        app.state.avatar_store.claim(generation_id)
        output = app.state.settings.avatar_outputs_dir / f"{generation_id}.mp4"
        output.write_bytes(b"video")
        app.state.avatar_store.transition(
            generation_id,
            status="completed",
            progress=100,
            output_path=str(output),
        )
        clock.value += timedelta(days=8)

        replay = _create(client, image, audio, headers={"Idempotency-Key": "expiring-request"})

    assert replay.status_code == 202
    assert replay.json()["id"] == generation_id
    assert replay.json()["status"] == "expired"
    assert replay.json()["video_url"] is None
    assert queue.submitted == [generation_id]
    assert not output.exists()


def test_longcat_does_not_claim_unsupported_framing_or_seed(tmp_path):
    from myvoice.avatar.mock_provider import MockAvatarProvider

    image, audio = _media(tmp_path)
    settings = _settings(
        tmp_path,
        avatar_provider="longcat",
        avatar_service_url="https://avatar.internal",
        avatar_service_api_key="secret",
    )
    app = _app(
        tmp_path,
        settings=settings,
        avatar_queue=_NoopQueue(),
        avatar_provider=MockAvatarProvider(delay_seconds=0),
    )

    with TestClient(app) as client:
        capability = client.get("/api/capabilities").json()["avatar_video"]
        square = _create(client, image, audio, data={"aspect_ratio": "1:1"})
        seeded = _create(
            client,
            image,
            audio,
            data={"aspect_ratio": "16:9", "seed": "42"},
        )
        defaulted = client.post(
            "/api/avatar-generations",
            data={"consent": "true", "resolution": "720p"},
            files={
                "image": ("portrait.png", image, "image/png"),
                "audio": ("voice.wav", audio, "audio/wav"),
            },
        )

    assert capability["options"]["aspect_ratios"] == ["16:9"]
    assert capability["options"]["seed_supported"] is False
    assert square.status_code == 422
    assert square.json()["detail"]["code"] == "AVATAR_ASPECT_RATIO_UNSUPPORTED"
    assert seeded.status_code == 422
    assert seeded.json()["detail"]["code"] == "AVATAR_SEED_UNSUPPORTED"
    assert defaulted.status_code == 202
    assert defaulted.json()["aspect_ratio"] == "16:9"


def test_concurrent_idempotency_race_returns_one_job_and_cleans_loser_staging(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from myvoice.avatar.media import PreparedAvatarAudio, PreparedAvatarImage
    from myvoice.avatar.service import AvatarService
    from myvoice.avatar.store import AvatarStore

    barrier = Barrier(2)

    class Media:
        def prepare_image(self, *, content, original_filename, destination):
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)
            return PreparedAvatarImage(destination, "image/png", len(content), 256, 256, "a" * 64)

        def prepare_audio(self, *, content, original_filename, destination):
            barrier.wait()
            destination.write_bytes(content)
            return PreparedAvatarAudio(
                destination, "audio/wav", len(content), 1.0, 16_000, 1, "b" * 64
            )

    store = AvatarStore(tmp_path / "database.sqlite3")
    store.initialize()
    queue = _NoopQueue()
    service = AvatarService(
        store=store,
        media=Media(),
        queue=queue,
        provider_name="mock",
        inputs_dir=tmp_path / "inputs",
        outputs_dir=tmp_path / "outputs",
        max_active_jobs=1,
        retention_days=7,
    )

    def create():
        return service.create(
            image_content=b"image",
            image_filename="image.png",
            audio_content=b"audio",
            audio_filename="audio.wav",
            consent=True,
            prompt=None,
            resolution="720p",
            aspect_ratio="1:1",
            seed=None,
            idempotency_key="same-request",
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _index: create(), range(2)))

    assert results[0]["id"] == results[1]["id"]
    assert queue.submitted == [results[0]["id"]]
    assert store.count_active() == 1
    assert len(list((tmp_path / "inputs").iterdir())) == 1

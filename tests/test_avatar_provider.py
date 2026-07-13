import asyncio
import json
import os
import subprocess
from pathlib import Path

import httpx
import pytest


def _run(coro):
    return asyncio.run(coro)


def _make_inputs(tmp_path: Path):
    from myvoice.avatar.provider import AvatarProviderInput

    image = tmp_path / "image.png"
    audio = tmp_path / "audio.wav"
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
            "color=red:s=256x256",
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
    return AvatarProviderInput(
        generation_id="generation-1",
        image_path=image,
        audio_path=audio,
        prompt="Natural motion",
        negative_prompt=None,
        resolution="720p",
        aspect_ratio="1:1",
        seed=42,
    )


def _mp4_bytes(tmp_path: Path) -> bytes:
    inputs = _make_inputs(tmp_path)
    path = tmp_path / "valid.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-loop",
            "1",
            "-i",
            str(inputs.image_path),
            "-i",
            str(inputs.audio_path),
            "-t",
            "0.4",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            "-y",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path.read_bytes()


def _silent_mp4_bytes(tmp_path: Path) -> bytes:
    path = tmp_path / "silent.mp4"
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
            "color=black:s=256x256",
            "-t",
            "0.4",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-y",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path.read_bytes()


def _probe_payload(
    *,
    duration: str = "0.4",
    width: int = 256,
    height: int = 256,
    streams: list[dict] | None = None,
) -> str:
    return json.dumps(
        {
            "format": {
                "format_name": "mov,mp4,m4a,3gp,3g2,mj2",
                "duration": duration,
            },
            "streams": streams
            or [
                {
                    "index": 0,
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": width,
                    "height": height,
                },
                {"index": 1, "codec_type": "audio", "codec_name": "aac"},
            ],
        }
    )


class Clock:
    def __init__(self) -> None:
        self.value = 100.0

    def __call__(self) -> float:
        return self.value


def test_mock_provider_is_idempotent_and_reports_real_clock_based_lifecycle(tmp_path) -> None:
    from myvoice.avatar.domain import AvatarStatus
    from myvoice.avatar.mock_provider import MockAvatarProvider

    clock = Clock()
    provider = MockAvatarProvider(delay_seconds=4, clock=clock)
    inputs = _make_inputs(tmp_path)

    first = _run(provider.create_job(inputs, idempotency_key="stable-key"))
    second = _run(provider.create_job(inputs, idempotency_key="stable-key"))
    assert first.id == second.id
    assert _run(provider.get_job_status(first.id)).status is AvatarStatus.QUEUED
    assert _run(provider.get_job_status(first.id)).progress == 0

    clock.value = 102
    processing = _run(provider.get_job_status(first.id))
    assert processing.status is AvatarStatus.PROCESSING
    assert processing.progress == 50

    clock.value = 103.5
    assert _run(provider.get_job_status(first.id)).status is AvatarStatus.ENCODING
    clock.value = 104.1
    completed = _run(provider.get_job_status(first.id))
    assert completed.status is AvatarStatus.COMPLETED
    assert completed.progress == 100


def test_longcat_sync_transport_is_reusable_across_separate_asyncio_runs() -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/generations/job-1"
        return httpx.Response(
            200,
            json={"id": "job-1", "status": "processing", "progress": 25},
        )

    client = httpx.Client(
        base_url="https://avatar.internal", transport=httpx.MockTransport(handler)
    )
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal", api_key="secret", client=client
    )

    first = _run(provider.get_job_status("job-1"))
    second = _run(provider.get_job_status("job-1"))
    _run(provider.aclose())

    assert first.progress == second.progress == 25
    assert client.is_closed is False
    client.close()


def test_longcat_applies_remaining_budget_as_per_request_http_timeout() -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider

    observed: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request.extensions["timeout"])
        return httpx.Response(
            200,
            json={"id": "job-1", "status": "processing", "progress": 25},
        )

    client = httpx.Client(
        base_url="https://avatar.internal", transport=httpx.MockTransport(handler)
    )
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal", api_key="secret", client=client
    )

    _run(provider.get_job_status("job-1", timeout_seconds=0.25))

    assert len(observed) == 1
    assert all(0 < value <= 0.25 for value in observed[0].values())
    client.close()


def test_mock_provider_cancel_failure_timeout_and_unknown_progress(tmp_path) -> None:
    from myvoice.avatar.domain import AvatarStatus
    from myvoice.avatar.mock_provider import MockAvatarProvider
    from myvoice.avatar.provider import AvatarProviderError

    inputs = _make_inputs(tmp_path)
    cancelled_provider = MockAvatarProvider(delay_seconds=10)
    job = _run(cancelled_provider.create_job(inputs, idempotency_key="cancel"))
    _run(cancelled_provider.cancel_job(job.id))
    assert _run(cancelled_provider.get_job_status(job.id)).status is AvatarStatus.CANCELLED

    failed_provider = MockAvatarProvider(delay_seconds=0, outcome="failed")
    failed = _run(failed_provider.create_job(inputs, idempotency_key="failure"))
    failed_status = _run(failed_provider.get_job_status(failed.id))
    assert failed_status.status is AvatarStatus.FAILED
    assert failed_status.error_code == "AVATAR_GENERATION_FAILED"
    assert failed_status.progress is None

    timeout_provider = MockAvatarProvider(delay_seconds=0, outcome="timeout")
    timeout = _run(timeout_provider.create_job(inputs, idempotency_key="timeout"))
    timeout_status = _run(timeout_provider.get_job_status(timeout.id))
    assert timeout_status.status is AvatarStatus.FAILED
    assert timeout_status.error_code == "AVATAR_PROVIDER_TIMEOUT"

    with pytest.raises(AvatarProviderError, match="não encontrado"):
        _run(timeout_provider.get_job_status("unknown"))


def test_mock_provider_materializes_real_private_mp4_and_health_checks_ffmpeg(tmp_path) -> None:
    from myvoice.avatar.mock_provider import MockAvatarProvider

    provider = MockAvatarProvider(delay_seconds=0)
    job = _run(provider.create_job(_make_inputs(tmp_path), idempotency_key="materialize"))
    destination = tmp_path / "private" / "result.mp4"
    artifact = _run(provider.materialize_result(job.id, destination))

    assert artifact.path == destination
    assert artifact.mime_type == "video/mp4"
    assert artifact.size_bytes == destination.stat().st_size
    assert len(artifact.sha256) == 64
    if os.name == "posix":
        assert destination.stat().st_mode & 0o777 == 0o600

    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=format_name,duration",
            "-of",
            "json",
            str(destination),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "mp4" in json.loads(probe.stdout)["format"]["format_name"]
    assert _run(provider.health_check()).healthy is True
    _run(provider.aclose())


def test_mock_health_requires_h264_and_aac_encoders() -> None:
    from myvoice.avatar.mock_provider import MockAvatarProvider

    commands: list[list[str]] = []

    def available(command, **_kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(
            command, 0, stdout=b" V..... libx264\n A..... aac\n", stderr=b""
        )

    healthy = _run(MockAvatarProvider(runner=available).health_check())
    assert healthy.healthy is True
    assert commands == [["ffmpeg", "-hide_banner", "-encoders"]]

    def missing_aac(command, **_kwargs):
        return subprocess.CompletedProcess(command, 0, stdout=b" V..... libx264\n", stderr=b"")

    unhealthy = _run(MockAvatarProvider(runner=missing_aac).health_check())
    assert unhealthy.healthy is False


def test_mock_materialization_hashes_video_without_reading_entire_file(
    tmp_path, monkeypatch
) -> None:
    from myvoice.avatar.mock_provider import MockAvatarProvider

    inputs = _make_inputs(tmp_path)
    original_read_bytes = Path.read_bytes

    def guarded_read_bytes(path):
        if path.suffix == ".mp4":
            raise AssertionError("video must be hashed as a stream")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    provider = MockAvatarProvider(delay_seconds=0)
    job = _run(provider.create_job(inputs, idempotency_key="stream-hash"))

    artifact = _run(provider.materialize_result(job.id, tmp_path / "result.mp4"))
    assert artifact.size_bytes > 0
    assert len(artifact.sha256) == 64


def test_mock_encoding_explicitly_restricts_both_input_protocols(tmp_path) -> None:
    from myvoice.avatar.mock_provider import MockAvatarProvider

    commands: list[list[str]] = []
    timeouts: list[float] = []

    def recording_runner(command, **kwargs):
        commands.append(command)
        if "-loop" in command:
            timeouts.append(kwargs["timeout"])
        return subprocess.run(command, **kwargs)

    provider = MockAvatarProvider(delay_seconds=0, runner=recording_runner)
    job = _run(provider.create_job(_make_inputs(tmp_path), idempotency_key="restricted"))
    _run(provider.materialize_result(job.id, tmp_path / "result.mp4", timeout_seconds=5))

    encoding = next(command for command in commands if "-loop" in command)
    input_indexes = [index for index, value in enumerate(encoding) if value == "-i"]
    whitelist_indexes = [
        index for index, value in enumerate(encoding) if value == "-protocol_whitelist"
    ]
    assert len(input_indexes) == len(whitelist_indexes) == 2
    for whitelist, input_index in zip(whitelist_indexes, input_indexes, strict=True):
        assert encoding[whitelist + 1] == "file,pipe"
        assert whitelist < input_index
    assert timeouts == [5]


def test_longcat_client_sends_fixed_authenticated_multipart_contract(tmp_path) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/v1/generations":
            assert request.headers["authorization"] == "Bearer secret"
            body = request.read()
            assert b'filename="image.png"' in body
            assert b'filename="audio.wav"' in body
            assert b"Natural motion" in body
            return httpx.Response(201, json={"id": "remote-1", "status": "queued"})
        if request.url.path == "/v1/generations/remote-1":
            return httpx.Response(
                200,
                json={"id": "remote-1", "status": "processing", "progress": 35},
            )
        if request.url.path == "/v1/generations/remote-1/cancel":
            return httpx.Response(202, json={"id": "remote-1", "status": "cancelled"})
        raise AssertionError(request.url)

    client = httpx.Client(
        base_url="https://avatar.internal", transport=httpx.MockTransport(handler)
    )
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal", api_key="secret", client=client
    )
    job = _run(provider.create_job(_make_inputs(tmp_path), idempotency_key="idem-1"))
    assert job.id == "remote-1"
    assert requests[0].headers["idempotency-key"] == "idem-1"
    assert _run(provider.get_job_status(job.id)).progress == 35
    _run(provider.cancel_job(job.id))
    assert requests[-1].url.path == "/v1/generations/remote-1/cancel"
    client.close()


def test_longcat_download_is_fixed_bounded_atomic_and_private(tmp_path) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider
    from myvoice.avatar.provider import AvatarProviderError

    payload = _mp4_bytes(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/generations/safe-id/video"
        assert request.url.query == b""
        return httpx.Response(200, content=payload, headers={"content-type": "video/mp4"})

    client = httpx.Client(
        base_url="https://avatar.internal", transport=httpx.MockTransport(handler)
    )
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal",
        api_key="secret",
        max_output_bytes=len(payload),
        client=client,
    )
    destination = tmp_path / "private" / "result.mp4"
    artifact = _run(provider.materialize_result("safe-id", destination))
    assert artifact.path.read_bytes() == payload
    assert not list(destination.parent.glob("avatar-download-*"))
    if os.name == "posix":
        assert destination.stat().st_mode & 0o777 == 0o600

    destination.write_bytes(b"existing")
    too_small = LongCatAvatarProvider(
        service_url="https://avatar.internal",
        api_key="secret",
        max_output_bytes=len(payload) - 1,
        client=client,
    )
    with pytest.raises(AvatarProviderError) as error:
        _run(too_small.materialize_result("safe-id", destination))
    assert error.value.code == "AVATAR_OUTPUT_TOO_LARGE"
    assert destination.read_bytes() == b"existing"
    assert not list(destination.parent.glob("avatar-download-*"))
    client.close()


def test_longcat_download_rejects_slow_drip_that_crosses_total_deadline(
    tmp_path, monkeypatch
) -> None:
    import myvoice.avatar.longcat_provider as longcat_module
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider
    from myvoice.avatar.provider import AvatarProviderError

    clock = [10.0]
    monkeypatch.setattr(longcat_module.time, "monotonic", lambda: clock[0])

    class SlowStream(httpx.SyncByteStream):
        def __iter__(self):
            clock[0] += 0.6
            yield b"first"
            clock[0] += 0.6
            yield b"second"

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            stream=SlowStream(),
            headers={"content-type": "video/mp4"},
        )

    client = httpx.Client(
        base_url="https://avatar.internal", transport=httpx.MockTransport(handler)
    )
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal", api_key="secret", client=client
    )

    with pytest.raises(AvatarProviderError) as captured:
        _run(provider.materialize_result("safe-id", tmp_path / "result.mp4", timeout_seconds=1))

    assert captured.value.code == "AVATAR_PROVIDER_TIMEOUT"
    assert not (tmp_path / "result.mp4").exists()
    client.close()


def test_longcat_rejects_fake_mp4_before_atomic_replace_and_cleans_download(tmp_path) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider
    from myvoice.avatar.provider import AvatarProviderError

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, content=b"not really an mp4", headers={"content-type": "video/mp4"}
        )

    client = httpx.Client(
        base_url="https://avatar.internal", transport=httpx.MockTransport(handler)
    )
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal", api_key="secret", client=client
    )
    destination = tmp_path / "private" / "result.mp4"
    destination.parent.mkdir()
    destination.write_bytes(b"existing")

    with pytest.raises(AvatarProviderError) as error:
        _run(provider.materialize_result("safe-id", destination))
    assert error.value.code == "AVATAR_PROVIDER_RESPONSE_INVALID"
    assert destination.read_bytes() == b"existing"
    assert not list(destination.parent.glob("avatar-download-*"))
    client.close()


def test_longcat_rejects_h264_mp4_without_audio_before_atomic_replace(tmp_path) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider
    from myvoice.avatar.provider import AvatarProviderError

    payload = _silent_mp4_bytes(tmp_path)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=payload, headers={"content-type": "video/mp4"})

    client = httpx.Client(
        base_url="https://avatar.internal", transport=httpx.MockTransport(handler)
    )
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal", api_key="secret", client=client
    )
    destination = tmp_path / "private" / "result.mp4"
    destination.parent.mkdir()
    destination.write_bytes(b"existing")

    with pytest.raises(AvatarProviderError) as error:
        _run(provider.materialize_result("safe-id", destination))
    assert error.value.code == "AVATAR_PROVIDER_RESPONSE_INVALID"
    assert destination.read_bytes() == b"existing"
    assert not list(destination.parent.glob("avatar-download-*"))
    client.close()


def test_longcat_download_probe_is_restricted_and_timeout_is_safe(tmp_path) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider
    from myvoice.avatar.provider import AvatarProviderError

    payload = _mp4_bytes(tmp_path)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=payload, headers={"content-type": "video/mp4"})

    commands: list[list[str]] = []

    def timeout_runner(command, **_kwargs):
        commands.append(command)
        raise subprocess.TimeoutExpired(command, 0.01, stderr=b"sensitive")

    client = httpx.Client(
        base_url="https://avatar.internal", transport=httpx.MockTransport(handler)
    )
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal",
        api_key="secret",
        client=client,
        runner=timeout_runner,
        probe_timeout_seconds=0.01,
    )
    destination = tmp_path / "private" / "result.mp4"
    destination.parent.mkdir()
    destination.write_bytes(b"existing")

    with pytest.raises(AvatarProviderError) as error:
        _run(provider.materialize_result("safe-id", destination))
    assert error.value.code == "AVATAR_PROVIDER_TIMEOUT"
    assert "sensitive" not in str(error.value)
    assert destination.read_bytes() == b"existing"
    assert not list(destination.parent.glob("avatar-download-*"))
    assert commands[0][-2:] != ["-protocol_whitelist", "file,pipe"]
    whitelist = commands[0].index("-protocol_whitelist")
    assert commands[0][whitelist + 1] == "file,pipe"
    assert whitelist < len(commands[0]) - 1
    client.close()


@pytest.mark.parametrize(
    ("probe_overrides", "streams"),
    [
        ({"duration": "0"}, None),
        ({"duration": "1.26"}, None),
        ({"width": 0}, None),
        ({"width": 4097}, None),
        (
            {},
            [
                {
                    "index": 0,
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 256,
                    "height": 256,
                },
                {
                    "index": 1,
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 256,
                    "height": 256,
                },
                {"index": 2, "codec_type": "audio", "codec_name": "aac"},
            ],
        ),
        (
            {},
            [
                {
                    "index": 0,
                    "codec_type": "video",
                    "codec_name": "h264",
                    "width": 256,
                    "height": 256,
                },
                {"index": 1, "codec_type": "audio", "codec_name": "aac"},
                {"index": 2, "codec_type": "audio", "codec_name": "aac"},
            ],
        ),
    ],
)
def test_longcat_rejects_video_metadata_outside_strict_bounds(
    tmp_path, probe_overrides, streams
) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider
    from myvoice.avatar.provider import AvatarProviderError

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"bounded", headers={"content-type": "video/mp4"})

    def runner(command, **_kwargs):
        return subprocess.CompletedProcess(
            command,
            0,
            stdout=_probe_payload(streams=streams, **probe_overrides),
            stderr="",
        )

    client = httpx.Client(
        base_url="https://avatar.internal", transport=httpx.MockTransport(handler)
    )
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal",
        api_key="secret",
        client=client,
        runner=runner,
        max_duration_seconds=1,
    )
    destination = tmp_path / "private" / "result.mp4"
    destination.parent.mkdir()
    destination.write_bytes(b"existing")

    with pytest.raises(AvatarProviderError) as error:
        _run(provider.materialize_result("safe-id", destination))
    assert error.value.code == "AVATAR_PROVIDER_RESPONSE_INVALID"
    assert destination.read_bytes() == b"existing"
    assert not list(destination.parent.glob("avatar-download-*"))
    client.close()


def test_longcat_fully_decodes_validated_video_before_replace(tmp_path) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider

    commands: list[list[str]] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"validated", headers={"content-type": "video/mp4"})

    def runner(command, **_kwargs):
        commands.append(command)
        stdout = _probe_payload() if command[0] == "ffprobe" else ""
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="")

    client = httpx.Client(
        base_url="https://avatar.internal", transport=httpx.MockTransport(handler)
    )
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal", api_key="secret", client=client, runner=runner
    )
    destination = tmp_path / "result.mp4"
    _run(provider.materialize_result("safe-id", destination))

    assert len(commands) == 2
    decode = commands[1]
    assert decode[:5] == ["ffmpeg", "-v", "error", "-xerror", "-protocol_whitelist"]
    assert decode[decode.index("-map") : decode.index("-map") + 2] == ["-map", "0:v:0"]
    assert "0:a:0" in decode
    assert decode[-3:] == ["-f", "null", "-"]
    client.close()


def test_longcat_reports_missing_ffmpeg_after_successful_ffprobe(tmp_path) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider
    from myvoice.avatar.provider import AvatarProviderError

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"validated", headers={"content-type": "video/mp4"})

    def runner(command, **_kwargs):
        if command[0] == "ffprobe":
            return subprocess.CompletedProcess(command, 0, stdout=_probe_payload(), stderr="")
        raise FileNotFoundError(command[0])

    client = httpx.Client(
        base_url="https://avatar.internal", transport=httpx.MockTransport(handler)
    )
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal", api_key="secret", client=client, runner=runner
    )

    with pytest.raises(AvatarProviderError) as error:
        _run(provider.materialize_result("safe-id", tmp_path / "result.mp4"))
    assert error.value.code == "AVATAR_PROVIDER_UNAVAILABLE"
    assert error.value.message == "FFmpeg não está instalado"
    client.close()


def test_longcat_rejects_truncated_faststart_mp4_after_decode(tmp_path) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider
    from myvoice.avatar.provider import AvatarProviderError

    complete = _mp4_bytes(tmp_path)
    truncated = complete[: max(1, len(complete) // 2)]

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=truncated, headers={"content-type": "video/mp4"})

    client = httpx.Client(
        base_url="https://avatar.internal", transport=httpx.MockTransport(handler)
    )
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal", api_key="secret", client=client
    )
    destination = tmp_path / "private" / "result.mp4"
    destination.parent.mkdir()
    destination.write_bytes(b"existing")

    with pytest.raises(AvatarProviderError) as error:
        _run(provider.materialize_result("safe-id", destination))
    assert error.value.code == "AVATAR_PROVIDER_RESPONSE_INVALID"
    assert destination.read_bytes() == b"existing"
    assert not list(destination.parent.glob("avatar-download-*"))
    client.close()


def test_longcat_rejects_malformed_responses_and_maps_safe_errors(tmp_path) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider
    from myvoice.avatar.provider import AvatarProviderError

    def malformed(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id": 123, "status": "surprise", "output_url": "x"})

    client = httpx.Client(
        base_url="https://avatar.internal", transport=httpx.MockTransport(malformed)
    )
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal", api_key="secret", client=client
    )
    with pytest.raises(AvatarProviderError) as error:
        _run(provider.get_job_status("remote-1"))
    assert error.value.code == "AVATAR_PROVIDER_RESPONSE_INVALID"
    assert "output_url" not in str(error.value)
    client.close()

    def unavailable(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="internal secret stack trace")

    unavailable_client = httpx.Client(
        base_url="https://avatar.internal", transport=httpx.MockTransport(unavailable)
    )
    unavailable_provider = LongCatAvatarProvider(
        service_url="https://avatar.internal", api_key="secret", client=unavailable_client
    )
    with pytest.raises(AvatarProviderError) as error:
        _run(unavailable_provider.get_job_status("remote-1"))
    assert error.value.code == "AVATAR_PROVIDER_UNAVAILABLE"
    assert "secret stack" not in str(error.value)
    unavailable_client.close()


@pytest.mark.parametrize("operation", ["status", "cancel"])
@pytest.mark.parametrize(
    ("http_status", "expected_code", "expected_message"),
    [
        (403, "AVATAR_JOB_FORBIDDEN", "A geração de avatar não está disponível para este acesso."),
        (404, "AVATAR_JOB_NOT_FOUND", "A geração de avatar não foi encontrada."),
        (429, "AVATAR_QUOTA_EXCEEDED", "O limite de gerações de avatar foi atingido."),
    ],
)
def test_longcat_maps_job_http_errors_to_safe_stable_codes(
    operation, http_status, expected_code, expected_message
) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider
    from myvoice.avatar.provider import AvatarProviderError

    def rejected(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(http_status, text="stack token=super-secret")

    client = httpx.Client(
        base_url="https://avatar.internal", transport=httpx.MockTransport(rejected)
    )
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal", api_key="secret", client=client
    )

    with pytest.raises(AvatarProviderError) as error:
        if operation == "status":
            _run(provider.get_job_status("remote-1"))
        else:
            _run(provider.cancel_job("remote-1"))
    assert error.value.code == expected_code
    assert error.value.message == expected_message
    assert "secret" not in str(error.value)
    client.close()


@pytest.mark.parametrize(
    "error_fields",
    [
        {},
        {"error_code": "", "error_message": "failed"},
        {"error_code": 42, "error_message": "failed"},
    ],
)
def test_longcat_failed_status_requires_a_non_empty_string_error_code(
    tmp_path, error_fields
) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider
    from myvoice.avatar.provider import AvatarProviderError

    def failed(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id": "remote-1", "status": "failed", **error_fields})

    client = httpx.Client(base_url="https://avatar.internal", transport=httpx.MockTransport(failed))
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal", api_key="secret", client=client
    )
    with pytest.raises(AvatarProviderError) as error:
        _run(provider.get_job_status("remote-1"))
    assert error.value.code == "AVATAR_PROVIDER_RESPONSE_INVALID"
    client.close()


@pytest.mark.parametrize(
    ("remote_code", "expected_code", "expected_message"),
    [
        (
            "AVATAR_JOB_NOT_FOUND",
            "AVATAR_JOB_NOT_FOUND",
            "A geração de avatar não foi encontrada.",
        ),
        (
            "AVATAR_UNKNOWN_INTERNAL",
            "AVATAR_GENERATION_FAILED",
            "Não foi possível gerar o vídeo de avatar.",
        ),
    ],
)
def test_longcat_failed_status_does_not_require_a_remote_error_message(
    tmp_path, remote_code, expected_code, expected_message
) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider

    def failed(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"id": "remote-1", "status": "failed", "error_code": remote_code},
        )

    client = httpx.Client(base_url="https://avatar.internal", transport=httpx.MockTransport(failed))
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal", api_key="secret", client=client
    )

    status = _run(provider.get_job_status("remote-1"))
    assert status.error_code == expected_code
    assert status.error_message == expected_message
    client.close()


@pytest.mark.parametrize(
    ("remote_code", "expected_code"),
    [
        ("AVATAR_GPU_OUT_OF_MEMORY", "AVATAR_GPU_OUT_OF_MEMORY"),
        ("AVATAR_JOB_NOT_FOUND", "AVATAR_JOB_NOT_FOUND"),
        ("AVATAR_JOB_FORBIDDEN", "AVATAR_JOB_FORBIDDEN"),
        ("AVATAR_QUOTA_EXCEEDED", "AVATAR_QUOTA_EXCEEDED"),
        ("AVATAR_UNKNOWN_INTERNAL", "AVATAR_GENERATION_FAILED"),
        ("INVALID CODE\nX-Token: secret", "AVATAR_GENERATION_FAILED"),
    ],
)
def test_longcat_redacts_remote_failure_details_and_allowlists_codes(
    tmp_path, remote_code, expected_code
) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider

    remote_message = "stack trace token=super-secret\n" + "x" * 10_000

    def failed(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "remote-1",
                "status": "failed",
                "error_code": remote_code,
                "error_message": remote_message,
            },
        )

    client = httpx.Client(base_url="https://avatar.internal", transport=httpx.MockTransport(failed))
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal", api_key="secret", client=client
    )

    status = _run(provider.get_job_status("remote-1"))
    assert status.error_code == expected_code
    assert status.error_message is not None
    assert "stack" not in status.error_message.lower()
    assert "token" not in status.error_message.lower()
    assert "super-secret" not in status.error_message
    assert len(status.error_message) <= 200
    client.close()


def test_longcat_never_propagates_remote_error_fields_for_non_failed_status(tmp_path) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider

    def processing(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "remote-1",
                "status": "processing",
                "progress": 20,
                "error_code": "AVATAR_PROVIDER_TIMEOUT",
                "error_message": "token=super-secret stack trace",
            },
        )

    client = httpx.Client(
        base_url="https://avatar.internal", transport=httpx.MockTransport(processing)
    )
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal", api_key="secret", client=client
    )

    status = _run(provider.get_job_status("remote-1"))
    assert status.error_code is None
    assert status.error_message is None
    client.close()


def test_longcat_maps_create_transport_failures_to_stable_safe_error(tmp_path) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider
    from myvoice.avatar.provider import AvatarProviderError

    def disconnected(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection included a secret", request=request)

    client = httpx.Client(
        base_url="https://avatar.internal", transport=httpx.MockTransport(disconnected)
    )
    provider = LongCatAvatarProvider(
        service_url="https://avatar.internal", api_key="secret", client=client
    )

    with pytest.raises(AvatarProviderError) as error:
        _run(provider.create_job(_make_inputs(tmp_path), idempotency_key="stable"))
    assert error.value.code == "AVATAR_PROVIDER_UNAVAILABLE"
    assert "secret" not in str(error.value)
    client.close()


def test_provider_factory_requires_longcat_configuration_without_importing_torch(tmp_path) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider
    from myvoice.avatar.mock_provider import MockAvatarProvider
    from myvoice.avatar.provider import AvatarProviderError, create_avatar_provider
    from myvoice.config import Settings

    mock_settings = Settings(
        project_dir=tmp_path, data_dir=tmp_path / "data", deepseek_api_key=None
    )
    assert isinstance(create_avatar_provider(mock_settings), MockAvatarProvider)

    longcat_settings = Settings(
        project_dir=tmp_path,
        data_dir=tmp_path / "data",
        deepseek_api_key=None,
        avatar_provider="longcat",
    )
    with pytest.raises(AvatarProviderError, match="configuração"):
        create_avatar_provider(longcat_settings)

    configured = Settings(
        project_dir=tmp_path,
        data_dir=tmp_path / "data",
        deepseek_api_key=None,
        avatar_provider="longcat",
        avatar_service_url="https://avatar.internal",
        avatar_service_api_key="secret",
    )
    assert isinstance(create_avatar_provider(configured), LongCatAvatarProvider)


def test_provider_factory_forwards_custom_max_duration_to_longcat(tmp_path) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider
    from myvoice.avatar.provider import create_avatar_provider
    from myvoice.config import Settings

    settings = Settings(
        project_dir=tmp_path,
        data_dir=tmp_path / "data",
        deepseek_api_key=None,
        avatar_provider="longcat",
        avatar_service_url="https://avatar.internal",
        avatar_service_api_key="secret",
        avatar_max_duration_seconds=7,
    )

    provider = create_avatar_provider(settings)
    assert isinstance(provider, LongCatAvatarProvider)
    try:
        assert provider.max_duration_seconds == 7
    finally:
        _run(provider.aclose())


def test_provider_lifecycle_closes_only_owned_http_client(tmp_path) -> None:
    from myvoice.avatar.longcat_provider import LongCatAvatarProvider
    from myvoice.avatar.mock_provider import MockAvatarProvider

    mock = MockAvatarProvider()
    _run(mock.aclose())

    owned = LongCatAvatarProvider(service_url="https://avatar.internal", api_key="secret")
    assert owned._client.is_closed is False
    _run(owned.aclose())
    assert owned._client.is_closed is True

    injected_client = httpx.Client(base_url="https://avatar.internal")
    injected = LongCatAvatarProvider(
        service_url="https://ignored.internal", api_key="secret", client=injected_client
    )
    _run(injected.aclose())
    assert injected_client.is_closed is False
    injected_client.close()

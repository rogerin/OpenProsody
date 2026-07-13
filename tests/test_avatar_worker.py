import asyncio
import hashlib
import time
from pathlib import Path


class _Provider:
    def __init__(self, statuses, *, create_error=None, status_error=None) -> None:
        self.statuses = list(statuses)
        self.create_error = create_error
        self.status_error = status_error
        self.created = 0
        self.polled: list[str] = []
        self.cancelled: list[str] = []
        self.timeouts: list[tuple[str, float | None]] = []

    async def create_job(self, input_data, *, idempotency_key, timeout_seconds=None):
        from myvoice.avatar.domain import AvatarStatus
        from myvoice.avatar.provider import ProviderJob

        self.created += 1
        self.timeouts.append(("create", timeout_seconds))
        assert idempotency_key == input_data.generation_id
        if self.create_error:
            raise self.create_error
        return ProviderJob("provider-1", AvatarStatus.QUEUED)

    async def get_job_status(self, job_id, *, timeout_seconds=None):
        self.polled.append(job_id)
        self.timeouts.append(("status", timeout_seconds))
        if self.status_error:
            raise self.status_error
        if len(self.statuses) > 1:
            return self.statuses.pop(0)
        return self.statuses[0]

    async def materialize_result(self, job_id, destination, *, timeout_seconds=None):
        from myvoice.avatar.provider import ProviderArtifact

        self.timeouts.append(("materialize", timeout_seconds))
        destination.write_bytes(b"safe-mp4")
        return ProviderArtifact(
            path=destination,
            mime_type="video/mp4",
            size_bytes=destination.stat().st_size,
            sha256=hashlib.sha256(destination.read_bytes()).hexdigest(),
        )

    async def cancel_job(self, job_id, *, timeout_seconds=None):
        self.cancelled.append(job_id)
        self.timeouts.append(("cancel", timeout_seconds))


def _generation(store, tmp_path, *, key="key"):
    generation_id = __import__("uuid").uuid4()
    root = tmp_path / "inputs" / str(generation_id)
    root.mkdir(parents=True)
    image = root / "image.png"
    audio = root / "audio.wav"
    image.write_bytes(b"image")
    audio.write_bytes(b"audio")
    return store.create_generation(
        generation_id=str(generation_id),
        provider="mock",
        idempotency_key=key,
        request_fingerprint="f" * 64,
        image_path=str(image),
        image_sha256="a" * 64,
        image_mime_type="image/png",
        image_size_bytes=5,
        audio_path=str(audio),
        audio_sha256="b" * 64,
        audio_mime_type="audio/wav",
        audio_size_bytes=5,
        audio_duration_seconds=1.0,
        duration_seconds=1.0,
        resolution="720p",
        aspect_ratio="1:1",
        consent_version="avatar-consent-v1",
    )


def _store(tmp_path):
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "database.sqlite3")
    store.initialize()
    return store


def test_runner_completes_provider_job_and_materializes_private_output(tmp_path) -> None:
    from myvoice.avatar.domain import AvatarStatus
    from myvoice.avatar.provider import ProviderJobStatus
    from myvoice.avatar.worker import AvatarRunner

    store = _store(tmp_path)
    generation = _generation(store, tmp_path)
    provider = _Provider(
        [
            ProviderJobStatus("provider-1", AvatarStatus.PROCESSING, 30),
            ProviderJobStatus("provider-1", AvatarStatus.ENCODING, 80),
            ProviderJobStatus("provider-1", AvatarStatus.COMPLETED, 100),
        ]
    )
    runner = AvatarRunner(
        store=store,
        provider=provider,
        output_dir=tmp_path / "outputs",
        timeout_seconds=5,
        poll_interval_seconds=0,
    )

    completed = runner.process(generation["id"])

    assert completed["status"] == "completed"
    assert completed["progress"] == 100
    assert Path(completed["output_path"]).read_bytes() == b"safe-mp4"
    assert completed["provider_job_id"] == "provider-1"
    assert [event["status"] for event in store.list_events(generation["id"])][-2:] == [
        "encoding",
        "completed",
    ]


def test_runner_resumes_an_attached_provider_job_without_creating_another(tmp_path) -> None:
    from myvoice.avatar.domain import AvatarStatus
    from myvoice.avatar.provider import ProviderJobStatus
    from myvoice.avatar.worker import AvatarRunner

    store = _store(tmp_path)
    generation = _generation(store, tmp_path)
    store.claim(generation["id"])
    store.attach_provider_job(generation["id"], "provider-1")
    provider = _Provider([ProviderJobStatus("provider-1", AvatarStatus.COMPLETED, 100)])

    result = AvatarRunner(
        store=store,
        provider=provider,
        output_dir=tmp_path / "outputs",
        timeout_seconds=5,
        poll_interval_seconds=0,
    ).process(generation["id"])

    assert result["status"] == "completed"
    assert provider.created == 0
    assert provider.polled == ["provider-1"]


def test_runner_maps_provider_and_unexpected_errors_without_leaking_secrets(tmp_path) -> None:
    from myvoice.avatar.provider import AvatarProviderError
    from myvoice.avatar.worker import AvatarRunner

    for suffix, error, expected_code, forbidden in (
        (
            "provider",
            AvatarProviderError("AVATAR_PROVIDER_UNAVAILABLE", "Serviço indisponível"),
            "AVATAR_PROVIDER_UNAVAILABLE",
            "",
        ),
        ("unexpected", RuntimeError("token=super-secret"), "AVATAR_GENERATION_FAILED", "secret"),
    ):
        root = tmp_path / suffix
        store = _store(root)
        generation = _generation(store, root)
        provider = _Provider([], create_error=error)
        failed = AvatarRunner(
            store=store,
            provider=provider,
            output_dir=root / "outputs",
            timeout_seconds=5,
            poll_interval_seconds=0,
        ).process(generation["id"])

        assert failed["status"] == "failed"
        assert failed["error_code"] == expected_code
        serialized = str(store.list_events(generation["id"])) + str(failed)
        if forbidden:
            assert forbidden not in serialized


def test_runner_times_out_monotonically_and_attempts_provider_cancellation(tmp_path) -> None:
    from myvoice.avatar.domain import AvatarStatus
    from myvoice.avatar.provider import ProviderJobStatus
    from myvoice.avatar.worker import AvatarRunner

    class Clock:
        value = 0.0

        def __call__(self):
            return self.value

    clock = Clock()

    async def advance(_seconds):
        clock.value += 0.6
        await asyncio.sleep(0)

    store = _store(tmp_path)
    generation = _generation(store, tmp_path)
    provider = _Provider([ProviderJobStatus("provider-1", AvatarStatus.PROCESSING, 10)])
    failed = AvatarRunner(
        store=store,
        provider=provider,
        output_dir=tmp_path / "outputs",
        timeout_seconds=1,
        poll_interval_seconds=0.1,
        clock=clock,
        sleeper=advance,
    ).process(generation["id"])

    assert failed["status"] == "failed"
    assert failed["error_code"] == "AVATAR_PROVIDER_TIMEOUT"
    assert provider.cancelled == ["provider-1"]


def test_runner_timeout_budget_includes_provider_job_creation(tmp_path) -> None:
    from myvoice.avatar.domain import AvatarStatus
    from myvoice.avatar.provider import ProviderJob, ProviderJobStatus
    from myvoice.avatar.worker import AvatarRunner

    class Clock:
        value = 0.0

        def __call__(self):
            return self.value

    clock = Clock()

    class SlowCreate(_Provider):
        async def create_job(self, input_data, *, idempotency_key, timeout_seconds=None):
            self.created += 1
            clock.value = 2.0
            return ProviderJob("provider-1", AvatarStatus.QUEUED)

    store = _store(tmp_path)
    generation = _generation(store, tmp_path)
    provider = SlowCreate([ProviderJobStatus("provider-1", AvatarStatus.PROCESSING, progress=10)])
    failed = AvatarRunner(
        store=store,
        provider=provider,
        output_dir=tmp_path / "outputs",
        timeout_seconds=1,
        poll_interval_seconds=0,
        clock=clock,
    ).process(generation["id"])

    assert failed["status"] == "failed"
    assert failed["error_code"] == "AVATAR_PROVIDER_TIMEOUT"
    assert provider.polled == []
    assert provider.cancelled == ["provider-1"]


def test_runner_passes_decreasing_remaining_budget_to_every_provider_operation(tmp_path) -> None:
    from myvoice.avatar.domain import AvatarStatus
    from myvoice.avatar.provider import ProviderJobStatus
    from myvoice.avatar.worker import AvatarRunner

    class Clock:
        value = 10.0

        def __call__(self):
            return self.value

    clock = Clock()

    async def advance(_seconds):
        clock.value += 0.4
        await asyncio.sleep(0)

    store = _store(tmp_path)
    generation = _generation(store, tmp_path)
    provider = _Provider(
        [
            ProviderJobStatus("provider-1", AvatarStatus.PROCESSING, 40),
            ProviderJobStatus("provider-1", AvatarStatus.COMPLETED, 100),
        ]
    )
    result = AvatarRunner(
        store=store,
        provider=provider,
        output_dir=tmp_path / "outputs",
        timeout_seconds=2,
        poll_interval_seconds=0.1,
        clock=clock,
        sleeper=advance,
    ).process(generation["id"])

    assert result["status"] == "completed"
    operations = [item[0] for item in provider.timeouts]
    budgets = [item[1] for item in provider.timeouts]
    assert operations == ["create", "status", "status", "materialize"]
    assert all(budget is not None and budget > 0 for budget in budgets)
    assert budgets == sorted(budgets, reverse=True)


def test_runner_never_executes_a_queued_job_cancelled_before_claim(tmp_path) -> None:
    from myvoice.avatar.worker import AvatarRunner

    store = _store(tmp_path)
    generation = _generation(store, tmp_path)
    store.request_cancellation(generation["id"])
    provider = _Provider([])

    result = AvatarRunner(
        store=store,
        provider=provider,
        output_dir=tmp_path / "outputs",
        timeout_seconds=5,
        poll_interval_seconds=0,
    ).process(generation["id"])

    assert result["status"] == "cancelled"
    assert provider.created == 0


def test_runner_cooperatively_cancels_processing_provider_job(tmp_path) -> None:
    from myvoice.avatar.domain import AvatarStatus
    from myvoice.avatar.provider import ProviderJobStatus
    from myvoice.avatar.worker import AvatarRunner

    store = _store(tmp_path)
    generation = _generation(store, tmp_path)

    class CancellingProvider(_Provider):
        async def get_job_status(self, job_id, *, timeout_seconds=None):
            store.request_cancellation(generation["id"])
            return ProviderJobStatus(job_id, AvatarStatus.PROCESSING, 20)

    provider = CancellingProvider([])
    result = AvatarRunner(
        store=store,
        provider=provider,
        output_dir=tmp_path / "outputs",
        timeout_seconds=5,
        poll_interval_seconds=0,
    ).process(generation["id"])

    assert result["status"] == "cancelled"
    assert provider.cancelled == ["provider-1"]


def test_runner_honors_cancellation_requested_while_result_is_materializing(tmp_path) -> None:
    from myvoice.avatar.domain import AvatarStatus
    from myvoice.avatar.provider import ProviderJobStatus
    from myvoice.avatar.worker import AvatarRunner

    store = _store(tmp_path)
    generation = _generation(store, tmp_path)

    class CancellingMaterializer(_Provider):
        async def materialize_result(self, job_id, destination, *, timeout_seconds=None):
            artifact = await super().materialize_result(
                job_id, destination, timeout_seconds=timeout_seconds
            )
            store.request_cancellation(generation["id"])
            return artifact

    provider = CancellingMaterializer(
        [ProviderJobStatus("provider-1", AvatarStatus.COMPLETED, 100)]
    )
    result = AvatarRunner(
        store=store,
        provider=provider,
        output_dir=tmp_path / "outputs",
        timeout_seconds=5,
        poll_interval_seconds=0,
    ).process(generation["id"])

    assert result["status"] == "cancelled"
    assert provider.cancelled == ["provider-1"]
    assert not (tmp_path / "outputs" / f"{generation['id']}.mp4").exists()


def test_runner_timeout_budget_includes_result_materialization(tmp_path) -> None:
    from myvoice.avatar.domain import AvatarStatus
    from myvoice.avatar.provider import ProviderJobStatus
    from myvoice.avatar.worker import AvatarRunner

    class Clock:
        value = 0.0

        def __call__(self):
            return self.value

    clock = Clock()
    store = _store(tmp_path)
    generation = _generation(store, tmp_path)

    class SlowMaterializer(_Provider):
        async def materialize_result(self, job_id, destination, *, timeout_seconds=None):
            artifact = await super().materialize_result(
                job_id, destination, timeout_seconds=timeout_seconds
            )
            clock.value = 2.0
            return artifact

    provider = SlowMaterializer([ProviderJobStatus("provider-1", AvatarStatus.COMPLETED, 100)])
    result = AvatarRunner(
        store=store,
        provider=provider,
        output_dir=tmp_path / "outputs",
        timeout_seconds=1,
        poll_interval_seconds=0,
        clock=clock,
    ).process(generation["id"])

    assert result["status"] == "failed"
    assert result["error_code"] == "AVATAR_PROVIDER_TIMEOUT"
    assert provider.cancelled == ["provider-1"]
    assert not (tmp_path / "outputs" / f"{generation['id']}.mp4").exists()


def test_queue_recovers_pending_fifo_and_does_not_run_cancelled_work(tmp_path) -> None:
    from myvoice.avatar.worker import AvatarQueue

    store = _store(tmp_path)
    first = _generation(store, tmp_path, key="first")
    second = _generation(store, tmp_path, key="second")
    store.request_cancellation(second["id"])

    class Runner:
        def __init__(self):
            self.processed = []

        def process(self, generation_id):
            self.processed.append(generation_id)
            return store.get(generation_id)

    runner = Runner()
    queue = AvatarQueue(store=store, runner=runner)
    futures = queue.start()
    [future.result(timeout=2) for future in futures]
    queue.shutdown()

    assert runner.processed == [first["id"]]


def test_queue_shutdown_is_bounded_when_provider_honors_remaining_budget(tmp_path) -> None:
    from myvoice.avatar.provider import AvatarProviderError
    from myvoice.avatar.worker import AvatarQueue, AvatarRunner

    class BudgetProvider:
        async def create_job(self, input_data, *, idempotency_key, timeout_seconds=None):
            assert timeout_seconds is not None
            await asyncio.sleep(timeout_seconds)
            raise AvatarProviderError("AVATAR_PROVIDER_TIMEOUT", "A operação excedeu o prazo")

    store = _store(tmp_path)
    generation = _generation(store, tmp_path)
    runner = AvatarRunner(
        store=store,
        provider=BudgetProvider(),
        output_dir=tmp_path / "outputs",
        timeout_seconds=0.05,
        poll_interval_seconds=0,
    )
    queue = AvatarQueue(store=store, runner=runner)

    started = time.monotonic()
    future = queue.submit(generation["id"])
    queue.shutdown()
    elapsed = time.monotonic() - started

    assert future.result()["error_code"] == "AVATAR_PROVIDER_TIMEOUT"
    assert elapsed < 0.5


def test_runner_never_sleeps_past_the_remaining_job_deadline(tmp_path) -> None:
    from myvoice.avatar.domain import AvatarStatus
    from myvoice.avatar.provider import ProviderJobStatus
    from myvoice.avatar.worker import AvatarRunner

    class Clock:
        value = 100.0

        def __call__(self):
            return self.value

    clock = Clock()
    sleeps: list[float] = []

    async def advance(seconds: float) -> None:
        sleeps.append(seconds)
        clock.value += seconds

    store = _store(tmp_path)
    generation = _generation(store, tmp_path)
    provider = _Provider([ProviderJobStatus("provider-1", AvatarStatus.PROCESSING, 10)])
    result = AvatarRunner(
        store=store,
        provider=provider,
        output_dir=tmp_path / "outputs",
        timeout_seconds=1,
        poll_interval_seconds=30,
        clock=clock,
        sleeper=advance,
    ).process(generation["id"])

    assert result["error_code"] == "AVATAR_PROVIDER_TIMEOUT"
    assert sleeps == [1]

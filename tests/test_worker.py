from importlib.util import find_spec

from myvoice.store import SQLiteStore


class _RecordingEngine:
    def __init__(self) -> None:
        self.calls = []

    def synthesize(self, request, destination) -> None:
        self.calls.append((request, destination))
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"RIFF-generated")


class _FailingEngine:
    def synthesize(self, request, destination) -> None:
        raise RuntimeError("Não baixou o peso: token=nao-vaze-isto")


def test_worker_completes_a_persisted_synthesis_job(tmp_path) -> None:
    try:
        spec = find_spec("myvoice.worker")
    except ModuleNotFoundError:
        spec = None
    assert spec is not None, "the synthesis worker module must exist"

    from myvoice.worker import SynthesisRunner

    store = SQLiteStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    reference = tmp_path / "reference.wav"
    reference.write_bytes(b"RIFF-reference")
    voice = store.create_voice(
        name="Voz",
        transcript="Minha transcrição.",
        reference_path=str(reference),
        reference_sha256="c" * 64,
        duration_seconds=5.0,
    )
    synthesis = store.create_synthesis(
        voice_id=voice["id"],
        adaptation_id=None,
        state_code="CE",
        original_text="Estou aqui.",
        spoken_text="Tô aqui.",
        speed=0.95,
        steps=16,
    )
    engine = _RecordingEngine()
    runner = SynthesisRunner(store=store, engine=engine, output_dir=tmp_path / "outputs")

    completed = runner.process(synthesis["id"])

    assert completed["status"] == "completed"
    assert completed["error"] is None
    assert completed["output_path"].endswith(f"{synthesis['id']}.wav")
    assert len(engine.calls) == 1
    request, destination = engine.calls[0]
    assert request.text == "Tô aqui."
    assert request.reference_text == "Minha transcrição."
    assert request.speed == 0.95
    assert request.steps == 16
    assert destination.read_bytes() == b"RIFF-generated"
    assert [event["message"] for event in store.list_synthesis_events(synthesis["id"])] == [
        "O trabalho saiu da fila e o OmniVoice começou o processamento.",
        "Preparando a amostra de voz e o modelo local.",
        "Áudio WAV criado e guardado somente nesta máquina.",
    ]


def test_worker_records_a_safe_error_event_when_inference_fails(tmp_path) -> None:
    from myvoice.worker import SynthesisRunner

    store = SQLiteStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    reference = tmp_path / "reference.wav"
    reference.write_bytes(b"RIFF-reference")
    voice = store.create_voice(
        name="Voz",
        transcript="Minha transcrição.",
        reference_path=str(reference),
        reference_sha256="7" * 64,
        duration_seconds=5.0,
    )
    synthesis = store.create_synthesis(
        voice_id=voice["id"],
        adaptation_id=None,
        state_code="CE",
        original_text="Estou aqui.",
        spoken_text="Tô aqui.",
        speed=1.0,
        steps=16,
    )

    failed = SynthesisRunner(
        store=store,
        engine=_FailingEngine(),
        output_dir=tmp_path / "outputs",
    ).process(synthesis["id"])

    events = store.list_synthesis_events(synthesis["id"])
    assert failed["status"] == "failed"
    assert failed["error"] == "Não baixou o peso: token=[redigido]"
    assert events[-1]["level"] == "error"
    assert events[-1]["message"] == "A geração falhou: Não baixou o peso: token=[redigido]"


def test_queue_recovers_old_jobs_and_keeps_inference_sequential() -> None:
    from myvoice import worker

    SynthesisQueue = getattr(worker, "SynthesisQueue", None)
    assert SynthesisQueue is not None, "the durable queue must exist"

    calls: list[str] = []

    class Store:
        @staticmethod
        def recover_pending_syntheses() -> list[str]:
            return ["old-job"]

    class Runner:
        @staticmethod
        def process(job_id: str) -> dict:
            calls.append(job_id)
            return {"id": job_id}

    queue = SynthesisQueue(store=Store(), runner=Runner())
    recovered = queue.start()
    submitted = queue.submit("new-job")

    assert recovered[0].result(timeout=2) == {"id": "old-job"}
    assert submitted.result(timeout=2) == {"id": "new-job"}
    queue.shutdown()
    assert calls == ["old-job", "new-job"]

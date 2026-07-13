import json
import signal
from pathlib import Path
from threading import Event


def _wav(path: Path, seconds: float) -> None:
    import wave

    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16_000)
        output.writeframes(b"\0\0" * int(16_000 * seconds))


def test_builds_official_avatar_15_plan_from_audio_duration(tmp_path):
    from avatar_service.backend import LongCatCommandBackend

    repo, weights = tmp_path / "repo", tmp_path / "weights"
    repo.mkdir()
    weights.mkdir()
    image, audio = tmp_path / "image.png", tmp_path / "audio.wav"
    image.write_bytes(b"image")
    _wav(audio, 7)
    backend = LongCatCommandBackend(
        repo_dir=repo,
        weights_dir=weights,
        work_dir=tmp_path / "work",
        gpu_count=2,
        timeout_seconds=30,
    )

    plan = backend.build_plan(
        job_id="job-1",
        image_path=image,
        audio_path=audio,
        prompt="A person is speaking",
        resolution="720p",
    )

    assert json.loads(plan.input_json.read_text()) == {
        "prompt": "A person is speaking",
        "cond_image": str(image.resolve()),
        "cond_audio": {"person1": str(audio.resolve())},
    }
    assert plan.num_segments == 3
    assert plan.command == [
        "torchrun",
        "--nproc_per_node=2",
        str(repo / "run_demo_avatar_single_audio_to_video.py"),
        "--context_parallel_size=2",
        f"--checkpoint_dir={weights}",
        "--stage_1=ai2v",
        f"--input_json={plan.input_json}",
        "--num_segments=3",
        "--resolution=720p",
        f"--output_dir={plan.raw_output_dir}",
        "--use_distill",
        "--model_type=avatar-v1.5",
        "--use_int8",
    ]


def test_cancel_escalates_from_term_to_kill_for_process_group(tmp_path, monkeypatch):
    from avatar_service.backend import BackendCancelled, LongCatCommandBackend

    signals = []

    class Process:
        pid = 4321

        def poll(self):
            return None

        def wait(self, timeout=None):
            if timeout is not None:
                raise __import__("subprocess").TimeoutExpired("torchrun", timeout)
            return -signal.SIGKILL

    monkeypatch.setattr(
        "avatar_service.backend.os.killpg",
        lambda pid, sent_signal: signals.append((pid, sent_signal)),
    )
    backend = LongCatCommandBackend(
        repo_dir=tmp_path / "repo",
        weights_dir=tmp_path / "weights",
        work_dir=tmp_path / "work",
        gpu_count=1,
        timeout_seconds=1,
    )
    cancel = Event()
    cancel.set()

    try:
        backend._wait_for_process(Process(), cancel, deadline=10)
    except BackendCancelled:
        pass
    else:
        raise AssertionError("cancel should stop inference")

    assert signals == [(4321, signal.SIGTERM), (4321, signal.SIGKILL)]


def test_readiness_requires_cuda_repo_script_and_weights(tmp_path):
    from avatar_service.backend import LongCatCommandBackend

    backend = LongCatCommandBackend(
        repo_dir=tmp_path / "missing-repo",
        weights_dir=tmp_path / "missing-weights",
        work_dir=tmp_path / "work",
        gpu_count=1,
        timeout_seconds=1,
        cuda_available=lambda: False,
    )

    ready, reason = backend.ready()

    assert ready is False
    assert reason == "CUDA/GPU indisponível"


def test_readiness_rejects_incomplete_checkpoint_even_when_directory_exists(tmp_path):
    from avatar_service.backend import LongCatCommandBackend

    repo, weights = tmp_path / "repo", tmp_path / "models" / "LongCat-Video-Avatar-1.5"
    repo.mkdir()
    weights.mkdir(parents=True)
    (repo / "run_demo_avatar_single_audio_to_video.py").write_text("# pinned")
    backend = LongCatCommandBackend(
        repo_dir=repo,
        weights_dir=weights,
        work_dir=tmp_path / "work",
        gpu_count=1,
        timeout_seconds=1,
        cuda_available=lambda: True,
    )

    ready, reason = backend.ready()

    assert ready is False
    assert reason == "Checkpoint LongCat incompleto"


def test_postprocess_is_cancelled_as_a_process_group(tmp_path, monkeypatch):
    from avatar_service.backend import BackendCancelled, LongCatCommandBackend

    signals = []

    class Process:
        pid = 9876

        def poll(self):
            return None

        def wait(self, timeout=None):
            return -signal.SIGTERM

    monkeypatch.setattr(
        "avatar_service.backend.os.killpg",
        lambda pid, sent_signal: signals.append((pid, sent_signal)),
    )
    backend = LongCatCommandBackend(
        repo_dir=tmp_path / "repo",
        weights_dir=tmp_path / "weights",
        work_dir=tmp_path / "work",
        gpu_count=1,
        timeout_seconds=5,
        process_factory=lambda *_args, **_kwargs: Process(),
    )
    cancel = Event()
    cancel.set()

    try:
        backend._postprocess(
            raw=tmp_path / "raw.mp4",
            audio=tmp_path / "audio.wav",
            destination=tmp_path / "result.mp4",
            duration=1,
            deadline=backend.clock() + 5,
            cancel=cancel,
        )
    except BackendCancelled:
        pass
    else:
        raise AssertionError("postprocess should honor cancellation")

    assert signals == [(9876, signal.SIGTERM)]


def test_successful_generation_removes_prompt_json_and_raw_workdir(tmp_path, monkeypatch):
    from avatar_service.backend import LongCatCommandBackend

    repo = tmp_path / "repo"
    weights = tmp_path / "models" / "LongCat-Video-Avatar-1.5"
    repo.mkdir()
    weights.mkdir(parents=True)
    image, audio = tmp_path / "image.png", tmp_path / "audio.wav"
    image.write_bytes(b"image")
    _wav(audio, 1)

    class Process:
        pid = 100

        def poll(self):
            return 0

    def process_factory(command, **_kwargs):
        output = Path(
            next(item.split("=", 1)[1] for item in command if item.startswith("--output_dir="))
        )
        output.mkdir(parents=True, exist_ok=True)
        (output / "ai2v_demo_1.mp4").write_bytes(b"raw")
        return Process()

    backend = LongCatCommandBackend(
        repo_dir=repo,
        weights_dir=weights,
        work_dir=tmp_path / "work",
        gpu_count=1,
        timeout_seconds=5,
        process_factory=process_factory,
        cuda_available=lambda: True,
    )
    monkeypatch.setattr(
        backend,
        "_postprocess",
        lambda **kwargs: kwargs["destination"].write_bytes(b"final"),
    )
    monkeypatch.setattr(backend, "ready", lambda: (True, None))
    destination = tmp_path / "result.mp4"

    backend.generate(
        job_id="job-clean",
        image_path=image,
        audio_path=audio,
        prompt="private prompt",
        resolution="480p",
        destination=destination,
        cancel=Event(),
        timeout_seconds=5,
    )

    assert destination.read_bytes() == b"final"
    assert not (tmp_path / "work" / "job-clean").exists()

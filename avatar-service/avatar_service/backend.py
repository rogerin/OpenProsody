"""Inference backends for the isolated service."""

from __future__ import annotations

import json
import math
import os
import shutil
import signal
import subprocess
import tempfile
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Protocol


class BackendError(RuntimeError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class BackendCancelled(BackendError):
    def __init__(self) -> None:
        super().__init__("AVATAR_JOB_CANCELLED")


class Backend(Protocol):
    def ready(self) -> tuple[bool, str | None]: ...

    def generate(
        self,
        *,
        job_id: str,
        image_path: Path,
        audio_path: Path,
        prompt: str | None,
        resolution: str,
        destination: Path,
        cancel: Event,
        timeout_seconds: float,
    ) -> Path: ...


class FakeBackend:
    def __init__(self, *, delay_seconds: float = 0.01) -> None:
        self.delay_seconds = delay_seconds

    def ready(self) -> tuple[bool, str | None]:
        return True, None

    def generate(
        self,
        *,
        job_id: str,
        image_path: Path,
        audio_path: Path,
        prompt: str | None,
        resolution: str,
        destination: Path,
        cancel: Event,
        timeout_seconds: float,
    ) -> Path:
        del image_path, audio_path, prompt, resolution
        started = time.monotonic()
        deadline = started + timeout_seconds
        ready_at = started + self.delay_seconds
        while time.monotonic() < min(deadline, ready_at):
            if cancel.wait(min(0.01, max(0, deadline - time.monotonic()))):
                raise BackendCancelled()
        if cancel.is_set():
            raise BackendCancelled()
        if time.monotonic() >= deadline:
            raise BackendError("AVATAR_PROVIDER_TIMEOUT")
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        destination.write_bytes(f"fake-mp4:{job_id}".encode())
        if os.name == "posix":
            os.chmod(destination, 0o600)
        return destination


@dataclass(frozen=True, slots=True)
class LongCatPlan:
    command: list[str]
    input_json: Path
    raw_output_dir: Path
    num_segments: int
    duration_seconds: float


class LongCatCommandBackend:
    """Pinned wrapper around the official Avatar 1.5 demo command."""

    def __init__(
        self,
        *,
        repo_dir: Path,
        weights_dir: Path,
        work_dir: Path,
        gpu_count: int,
        timeout_seconds: float,
        ffmpeg_binary: str = "ffmpeg",
        process_factory: Callable[..., subprocess.Popen] = subprocess.Popen,
        cuda_available: Callable[[], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
        termination_grace_seconds: float = 5,
    ) -> None:
        self.repo_dir = Path(repo_dir).resolve()
        self.weights_dir = Path(weights_dir).resolve()
        self.work_dir = Path(work_dir).resolve()
        self.gpu_count = gpu_count
        self.timeout_seconds = timeout_seconds
        self.ffmpeg_binary = ffmpeg_binary
        self.process_factory = process_factory
        self.cuda_available = cuda_available or _torch_cuda_available
        self.clock = clock
        self.termination_grace_seconds = termination_grace_seconds

    def ready(self) -> tuple[bool, str | None]:
        if not self.cuda_available():
            return False, "CUDA/GPU indisponível"
        if not (self.repo_dir / "run_demo_avatar_single_audio_to_video.py").is_file():
            return False, "Checkout LongCat fixado indisponível"
        base_weights = self.weights_dir.parent / "LongCat-Video"
        required_directories = (
            self.weights_dir / "base_model_int8",
            self.weights_dir / "whisper-large-v3",
            self.weights_dir / "scheduler",
            base_weights / "tokenizer",
            base_weights / "text_encoder",
            base_weights / "vae",
        )
        required_files = (
            self.weights_dir / "lora" / "dmd_lora.safetensors",
            self.weights_dir / "vocal_separator" / "Kim_Vocal_2.onnx",
        )
        if not all(path.is_dir() for path in required_directories) or not all(
            path.is_file() for path in required_files
        ):
            return False, "Checkpoint LongCat incompleto"
        return True, None

    def build_plan(
        self,
        *,
        job_id: str,
        image_path: Path,
        audio_path: Path,
        prompt: str | None,
        resolution: str,
    ) -> LongCatPlan:
        if resolution not in {"480p", "720p"}:
            raise BackendError("AVATAR_DURATION_UNSUPPORTED")
        duration = _wav_duration(audio_path)
        segments = _segments_for_duration(duration)
        job_work = self.work_dir / job_id
        raw_output = job_work / "raw"
        raw_output.mkdir(parents=True, exist_ok=True, mode=0o700)
        input_json = job_work / "input.json"
        input_json.write_text(
            json.dumps(
                {
                    "prompt": prompt or "A person is speaking naturally to the camera.",
                    "cond_image": str(Path(image_path).resolve()),
                    "cond_audio": {"person1": str(Path(audio_path).resolve())},
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        if os.name == "posix":
            os.chmod(input_json, 0o600)
        command = [
            "torchrun",
            f"--nproc_per_node={self.gpu_count}",
            str(self.repo_dir / "run_demo_avatar_single_audio_to_video.py"),
            f"--context_parallel_size={self.gpu_count}",
            f"--checkpoint_dir={self.weights_dir}",
            "--stage_1=ai2v",
            f"--input_json={input_json}",
            f"--num_segments={segments}",
            f"--resolution={resolution}",
            f"--output_dir={raw_output}",
            "--use_distill",
            "--model_type=avatar-v1.5",
            "--use_int8",
        ]
        return LongCatPlan(command, input_json, raw_output, segments, duration)

    def generate(
        self,
        *,
        job_id: str,
        image_path: Path,
        audio_path: Path,
        prompt: str | None,
        resolution: str,
        destination: Path,
        cancel: Event,
        timeout_seconds: float,
    ) -> Path:
        ready, _reason = self.ready()
        if not ready:
            raise BackendError("AVATAR_PROVIDER_UNAVAILABLE")
        deadline = self.clock() + min(timeout_seconds, self.timeout_seconds)
        plan = self.build_plan(
            job_id=job_id,
            image_path=image_path,
            audio_path=audio_path,
            prompt=prompt,
            resolution=resolution,
        )
        log_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=plan.raw_output_dir, prefix="longcat-", suffix=".log", delete=False
            ) as log:
                log_path = Path(log.name)
                process = self.process_factory(
                    plan.command,
                    cwd=self.repo_dir,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            self._wait_for_process(process, cancel, deadline=deadline)
            if process.poll() not in {0, None}:
                code = _classify_log(log_path)
                raise BackendError(code)
            raw = plan.raw_output_dir / (
                "ai2v_demo_1.mp4"
                if plan.num_segments == 1
                else f"video_continue_{plan.num_segments}.mp4"
            )
            if not raw.is_file():
                raise BackendError("AVATAR_GENERATION_FAILED")
            self._postprocess(
                raw=raw,
                audio=audio_path,
                destination=destination,
                duration=plan.duration_seconds,
                deadline=deadline,
                cancel=cancel,
            )
            if cancel.is_set():
                destination.unlink(missing_ok=True)
                raise BackendCancelled()
            return destination
        finally:
            if log_path is not None:
                log_path.unlink(missing_ok=True)
            try:
                shutil.rmtree(plan.input_json.parent)
            except OSError as error:
                destination.unlink(missing_ok=True)
                raise BackendError("AVATAR_STORAGE_FAILED") from error

    def _wait_for_process(
        self, process: subprocess.Popen, cancel: Event, *, deadline: float
    ) -> None:
        while process.poll() is None:
            if cancel.is_set():
                self._terminate_group(process)
                raise BackendCancelled()
            if self.clock() >= deadline:
                self._terminate_group(process)
                raise BackendError("AVATAR_PROVIDER_TIMEOUT")
            time.sleep(min(0.25, max(0.001, deadline - self.clock())))

    def _terminate_group(self, process: subprocess.Popen) -> None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=self.termination_grace_seconds)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                return
            process.wait()

    def _postprocess(
        self,
        *,
        raw: Path,
        audio: Path,
        destination: Path,
        duration: float,
        deadline: float,
        cancel: Event,
    ) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = destination.with_name(f".{destination.name}.tmp")
        command = [
            self.ffmpeg_binary,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            str(raw),
            "-protocol_whitelist",
            "file,pipe",
            "-i",
            str(audio),
            "-t",
            f"{duration:.3f}",
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(temporary),
        ]
        try:
            process = self.process_factory(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self._wait_for_process(process, cancel, deadline=deadline)
            if process.poll() != 0:
                raise BackendError("AVATAR_ENCODING_FAILED")
            temporary.replace(destination)
            if os.name == "posix":
                os.chmod(destination, 0o600)
        except FileNotFoundError as error:
            raise BackendError("AVATAR_ENCODING_FAILED") from error
        finally:
            temporary.unlink(missing_ok=True)


def _segments_for_duration(duration: float) -> int:
    initial = 93 / 25
    continuation = 80 / 25
    return 1 if duration <= initial else 1 + math.ceil((duration - initial) / continuation)


def _wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as audio:
            return audio.getnframes() / audio.getframerate()
    except (wave.Error, OSError, ZeroDivisionError) as error:
        raise BackendError("AVATAR_AUDIO_INVALID") from error


def _classify_log(path: Path) -> str:
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - 64 * 1024))
            tail = stream.read().lower()
    except OSError:
        return "AVATAR_GENERATION_FAILED"
    return (
        "AVATAR_GPU_OUT_OF_MEMORY"
        if b"out of memory" in tail or b"cuda oom" in tail
        else "AVATAR_GENERATION_FAILED"
    )


def _torch_cuda_available() -> bool:
    try:
        import torch

        return bool(torch.cuda.is_available())
    except ImportError:
        return False

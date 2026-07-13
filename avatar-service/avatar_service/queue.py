"""Single-concurrency durable runner for GPU work."""

from __future__ import annotations

import os
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

from avatar_service.backend import Backend, BackendCancelled, BackendError
from avatar_service.store import Store


class JobRunner:
    def __init__(
        self,
        *,
        store: Store,
        backend: Backend,
        output_dir: Path,
        timeout_seconds: float,
        max_output_bytes: int,
    ) -> None:
        self.store = store
        self.backend = backend
        self.output_dir = Path(output_dir)
        self.timeout_seconds = timeout_seconds
        self.max_output_bytes = max_output_bytes
        self._cancellations: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    def cancel(self, job_id: str) -> None:
        with self._lock:
            event = self._cancellations.get(job_id)
            if event is not None:
                event.set()

    def process(self, job_id: str) -> dict:
        job = self.store.claim(job_id)
        if job is None:
            current = self.store.get(job_id)
            if current is None:
                raise KeyError(job_id)
            return current
        cancel = threading.Event()
        if job["cancellation_requested"]:
            cancel.set()
        with self._lock:
            self._cancellations[job_id] = cancel
        destination = self.output_dir / f"{job_id}.mp4"
        try:
            result = self.backend.generate(
                job_id=job_id,
                image_path=Path(job["image_path"]),
                audio_path=Path(job["audio_path"]),
                prompt=job["prompt"],
                resolution=job["resolution"],
                destination=destination,
                cancel=cancel,
                timeout_seconds=self.timeout_seconds,
            )
            current = self.store.get(job_id)
            if cancel.is_set() or (current and current["cancellation_requested"]):
                result.unlink(missing_ok=True)
                return self.store.cancel(job_id)
            resolved = result.resolve()
            if not resolved.is_relative_to(self.output_dir.resolve()) or not resolved.is_file():
                raise BackendError("AVATAR_STORAGE_FAILED")
            size = resolved.stat().st_size
            if size <= 0 or size > self.max_output_bytes:
                resolved.unlink(missing_ok=True)
                raise BackendError("AVATAR_STORAGE_FAILED")
            if os.name == "posix":
                os.chmod(resolved, 0o600)
            return self.store.complete(job_id, str(resolved), size)
        except BackendCancelled:
            destination.unlink(missing_ok=True)
            return self.store.cancel(job_id)
        except BackendError as error:
            destination.unlink(missing_ok=True)
            return self.store.fail(job_id, error.code)
        except Exception:
            destination.unlink(missing_ok=True)
            return self.store.fail(job_id, "AVATAR_GENERATION_FAILED")
        finally:
            with self._lock:
                self._cancellations.pop(job_id, None)


class JobQueue:
    def __init__(self, *, store: Store, runner: JobRunner) -> None:
        self.store = store
        self.runner = runner
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="longcat-avatar")
        self._futures: dict[str, Future] = {}
        self._lock = threading.Lock()

    def start(self) -> list[Future]:
        return [self.submit(job_id) for job_id in self.store.recover_pending()]

    def submit(self, job_id: str) -> Future:
        with self._lock:
            existing = self._futures.get(job_id)
            if existing is not None and not existing.done():
                return existing
            future = self._executor.submit(self.runner.process, job_id)
            self._futures[job_id] = future
            return future

    def cancel(self, job_id: str) -> None:
        self.runner.cancel(job_id)

    def shutdown(self) -> None:
        with self._lock:
            pending = [job_id for job_id, future in self._futures.items() if not future.done()]
        for job_id in pending:
            self.store.request_cancel(job_id)
            self.runner.cancel(job_id)
        self._executor.shutdown(wait=True, cancel_futures=False)

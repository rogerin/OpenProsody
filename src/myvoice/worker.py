"""Sequential synthesis job execution."""

import re
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

from myvoice.engine import SynthesisInput
from myvoice.store import SQLiteStore


class SynthesisRunner:
    def __init__(self, *, store: SQLiteStore, engine: Any, output_dir: Path) -> None:
        self.store = store
        self.engine = engine
        self.output_dir = Path(output_dir)

    def process(self, synthesis_id: str) -> dict[str, Any]:
        synthesis = self.store.claim_synthesis(synthesis_id)
        if synthesis is None:
            existing = self.store.get_synthesis(synthesis_id)
            if existing is None:
                raise KeyError(f"Síntese não encontrada: {synthesis_id}")
            return existing
        output_path = self.output_dir / f"{synthesis_id}.wav"
        self.store.append_synthesis_event(
            synthesis_id,
            level="info",
            message="O trabalho saiu da fila e o OmniVoice começou o processamento.",
        )
        try:
            voice = self.store.get_voice(synthesis["voice_id"])
            if voice is None:
                raise KeyError("A voz de referência não foi encontrada")
            reference_text = voice["transcript"]
            if not reference_text:
                raise ValueError("A voz precisa de uma transcrição de referência")
            self.store.append_synthesis_event(
                synthesis_id,
                level="info",
                message="Preparando a amostra de voz e o modelo local.",
            )
            request = SynthesisInput(
                voice_id=voice["id"],
                reference_path=Path(voice["reference_path"]),
                reference_text=reference_text,
                text=synthesis["spoken_text"],
                speed=synthesis["speed"],
                steps=synthesis["steps"],
                progress=lambda message: self.store.append_synthesis_event(
                    synthesis_id,
                    level="info",
                    message=message,
                ),
            )
            self.engine.synthesize(request, output_path)
        except Exception as exc:
            output_path.unlink(missing_ok=True)
            failure_message = _safe_failure_message(exc)
            failed = self.store.update_synthesis_status(
                synthesis_id,
                status="failed",
                error=failure_message,
            )
            self.store.append_synthesis_event(
                synthesis_id,
                level="error",
                message=f"A geração falhou: {failure_message}",
            )
            return failed
        completed = self.store.update_synthesis_status(
            synthesis_id,
            status="completed",
            output_path=str(output_path),
        )
        self.store.append_synthesis_event(
            synthesis_id,
            level="info",
            message="Áudio WAV criado e guardado somente nesta máquina.",
        )
        return completed


class SynthesisQueue:
    """One-worker local queue backed by durable job state in SQLite."""

    def __init__(self, *, store: SQLiteStore, runner: SynthesisRunner) -> None:
        self.store = store
        self.runner = runner
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="omnivoice")
        self._started = False

    def start(self) -> list[Future[dict[str, Any]]]:
        if self._started:
            return []
        self._started = True
        return [self.submit(job_id) for job_id in self.store.recover_pending_syntheses()]

    def submit(self, synthesis_id: str) -> Future[dict[str, Any]]:
        return self._executor.submit(self.runner.process, synthesis_id)

    def shutdown(self) -> None:
        # Jobs que ainda não começaram permanecem como `queued` no SQLite e são
        # recuperados no próximo início; não faz sentido alongar o desligamento
        # executando toda a fila.
        self._executor.shutdown(wait=True, cancel_futures=True)


def _safe_failure_message(exc: Exception) -> str:
    """Keep a helpful local error without putting credentials in the SQLite log."""
    message = " ".join(str(exc).split()) or exc.__class__.__name__
    message = re.sub(
        r"(?i)\b(api[ _-]?key|authorization|token)\s*[:=]\s*\S+",
        r"\1=[redigido]",
        message,
    )
    message = re.sub(r"(https?://)[^/\s:@]+:[^@\s]+@", r"\1[redigido]@", message)
    return message[:1000]

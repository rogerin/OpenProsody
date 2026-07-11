"""OmniVoice inference adapter with lazy loading and prompt reuse."""

import os
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4


@dataclass(frozen=True, slots=True)
class SynthesisInput:
    voice_id: str
    reference_path: Path
    reference_text: str
    text: str
    speed: float
    steps: int
    progress: Callable[[str], None] | None = None


class OmniVoiceEngine:
    """Load OmniVoice once and reuse encoded reference prompts per voice."""

    def __init__(
        self,
        *,
        model_id: str = "k2-fsa/OmniVoice",
        device: str = "auto",
        model_loader: Callable[[str, str], Any] | None = None,
        audio_writer: Callable[[Path, Any, int], None] | None = None,
        prompt_cache_size: int = 16,
    ) -> None:
        self.model_id = model_id
        self.device = _detect_device() if device == "auto" else device
        self._model_loader = model_loader or _load_omnivoice
        self._audio_writer = audio_writer or _write_soundfile
        self._prompt_cache_size = prompt_cache_size
        self._model: Any | None = None
        self._prompt_cache: OrderedDict[tuple[str, str, int, str], Any] = OrderedDict()
        self._lock = threading.Lock()

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def synthesize(self, request: SynthesisInput, destination: Path) -> None:
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(f".{destination.stem}-{uuid4().hex}.tmp.wav")
        try:
            with self._lock:
                if self._model is None:
                    _notify_progress(
                        request,
                        "Carregando o modelo local. Na primeira vez, o checkpoint pode ser "
                        "baixado agora.",
                    )
                else:
                    _notify_progress(
                        request,
                        "Usando o modelo que já está carregado nesta sessão.",
                    )
                model = self._get_model()
                _notify_progress(request, "Modelo pronto. Preparando o prompt da voz.")
                prompt = self._get_prompt(model, request)
                _notify_progress(request, "Gerando a fala com a voz clonada.")
                generated = model.generate(
                    text=request.text,
                    language="pt",
                    voice_clone_prompt=prompt,
                    speed=request.speed,
                    num_step=request.steps,
                )
                _notify_progress(request, "Gravando o WAV local.")
                self._audio_writer(temporary, generated[0], model.sampling_rate)
            temporary.replace(destination)
            if os.name == "posix":
                os.chmod(destination, 0o600)
        finally:
            temporary.unlink(missing_ok=True)

    def _get_model(self) -> Any:
        if self._model is None:
            self._model = self._model_loader(self.model_id, self.device)
        return self._model

    def _get_prompt(self, model: Any, request: SynthesisInput) -> Any:
        key = (
            request.voice_id,
            str(request.reference_path),
            request.reference_path.stat().st_mtime_ns,
            request.reference_text,
        )
        if key in self._prompt_cache:
            self._prompt_cache.move_to_end(key)
            return self._prompt_cache[key]

        prompt = model.create_voice_clone_prompt(
            ref_audio=str(request.reference_path),
            ref_text=request.reference_text,
        )
        self._prompt_cache[key] = prompt
        while len(self._prompt_cache) > self._prompt_cache_size:
            self._prompt_cache.popitem(last=False)
        return prompt


def _detect_device() -> str:
    try:
        import torch
    except ImportError:
        return "cpu"
    if torch.cuda.is_available():
        return "cuda:0"
    if hasattr(torch, "xpu") and torch.xpu.is_available():
        return "xpu"
    if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def _load_omnivoice(model_id: str, device: str) -> Any:
    try:
        import torch
        from omnivoice import OmniVoice
    except ImportError as exc:
        raise RuntimeError("OmniVoice não está instalado. Rode: uv sync --extra inference") from exc
    dtype = torch.float32 if device == "cpu" else torch.float16
    return OmniVoice.from_pretrained(model_id, device_map=device, dtype=dtype)


def _write_soundfile(path: Path, audio: Any, sample_rate: int) -> None:
    import soundfile as sf

    sf.write(str(path), audio, sample_rate, format="WAV")


def _notify_progress(request: SynthesisInput, message: str) -> None:
    """Progress storage must never prevent a local audio generation."""
    if request.progress is None:
        return
    try:
        request.progress(message)
    except Exception:
        return

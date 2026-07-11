"""Safe local preparation of uploaded voice references."""

import hashlib
import subprocess
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path

from myvoice.config import ensure_private_directory


class AudioValidationError(ValueError):
    """Raised when an uploaded reference cannot be used safely."""


@dataclass(frozen=True, slots=True)
class PreparedAudio:
    path: Path
    duration_seconds: float
    sha256: str


class AudioProcessor:
    ALLOWED_EXTENSIONS = {".aac", ".flac", ".m4a", ".mp3", ".mp4", ".ogg", ".wav", ".webm"}

    def __init__(
        self,
        *,
        min_duration: float = 3,
        max_duration: float = 20,
        max_upload_bytes: int = 25 * 1024 * 1024,
        ffmpeg_binary: str = "ffmpeg",
    ) -> None:
        self.min_duration = min_duration
        self.max_duration = max_duration
        self.max_upload_bytes = max_upload_bytes
        self.ffmpeg_binary = ffmpeg_binary

    def prepare(
        self,
        *,
        content: bytes,
        original_filename: str,
        destination: Path,
    ) -> PreparedAudio:
        suffix = Path(original_filename or "").suffix.lower()
        if suffix not in self.ALLOWED_EXTENSIONS:
            raise AudioValidationError("Formato de áudio não aceito")
        if not content:
            raise AudioValidationError("O arquivo de áudio está vazio")
        if len(content) > self.max_upload_bytes:
            raise AudioValidationError("O arquivo de áudio ultrapassa o limite permitido")

        destination = Path(destination)
        ensure_private_directory(destination.parent)
        source_path: Path | None = None
        prepared_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=destination.parent, suffix=suffix, prefix="upload-", delete=False
            ) as source:
                source.write(content)
                source_path = Path(source.name)
            with tempfile.NamedTemporaryFile(
                dir=destination.parent, suffix=".wav", prefix="prepared-", delete=False
            ) as prepared:
                prepared_path = Path(prepared.name)

            self._convert(source_path, prepared_path)
            duration = self._wav_duration(prepared_path)
            if duration < self.min_duration or duration > self.max_duration:
                raise AudioValidationError(
                    f"A amostra precisa ter entre {self.min_duration:g} e "
                    f"{self.max_duration:g} segundos"
                )

            sha256 = hashlib.sha256(prepared_path.read_bytes()).hexdigest()
            prepared_path.replace(destination)
            prepared_path = None
            return PreparedAudio(
                path=destination,
                duration_seconds=duration,
                sha256=sha256,
            )
        finally:
            if source_path is not None:
                source_path.unlink(missing_ok=True)
            if prepared_path is not None:
                prepared_path.unlink(missing_ok=True)

    def _convert(self, source: Path, destination: Path) -> None:
        command = [
            self.ffmpeg_binary,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-i",
            str(source),
            "-t",
            str(self.max_duration + 0.25),
            "-vn",
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            "24000",
            "-threads",
            "1",
            "-c:a",
            "pcm_s16le",
            str(destination),
        ]
        try:
            subprocess.run(command, check=True, capture_output=True, timeout=90)
        except FileNotFoundError as exc:
            raise AudioValidationError("FFmpeg não está instalado") from exc
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            raise AudioValidationError("Não foi possível ler esse arquivo de áudio") from exc

    @staticmethod
    def _wav_duration(path: Path) -> float:
        try:
            with wave.open(str(path), "rb") as audio:
                return audio.getnframes() / audio.getframerate()
        except (wave.Error, ZeroDivisionError) as exc:
            raise AudioValidationError("O áudio convertido ficou inválido") from exc

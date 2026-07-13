"""Private, bounded normalization of talking-avatar uploads."""

import hashlib
import json
import os
import subprocess
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from myvoice.config import ensure_private_directory


class AvatarMediaValidationError(ValueError):
    """Raised when avatar input media is unsafe or incompatible."""


@dataclass(frozen=True, slots=True)
class PreparedAvatarImage:
    path: Path
    mime_type: str
    size_bytes: int
    width: int
    height: int
    sha256: str


@dataclass(frozen=True, slots=True)
class PreparedAvatarAudio:
    path: Path
    mime_type: str
    size_bytes: int
    duration_seconds: float
    sample_rate: int
    channels: int
    sha256: str


class AvatarMediaProcessor:
    """Normalize image and audio bytes without accepting remote inputs."""

    ALLOWED_IMAGE_CODECS = frozenset({"mjpeg", "png", "webp"})
    ALLOWED_IMAGE_FORMATS = frozenset(
        {
            ("mjpeg", "jpeg_pipe"),
            ("png", "png_pipe"),
            ("webp", "webp_pipe"),
            ("mjpeg", "image2"),
            ("png", "image2"),
            ("webp", "image2"),
        }
    )
    ALLOWED_AUDIO_FORMATS = frozenset(
        {
            "aac",
            "flac",
            "matroska,webm",
            "mov,mp4,m4a,3gp,3g2,mj2",
            "mp3",
            "ogg",
            "wav",
        }
    )
    ALLOWED_AUDIO_EXTENSIONS = frozenset(
        {".aac", ".flac", ".m4a", ".mp3", ".mp4", ".ogg", ".wav", ".webm"}
    )

    def __init__(
        self,
        *,
        max_image_bytes: int = 10 * 1024 * 1024,
        max_audio_bytes: int = 25 * 1024 * 1024,
        max_audio_duration_seconds: float = 15,
        min_image_dimension: int = 256,
        max_image_dimension: int = 4096,
        max_image_pixels: int = 4096 * 4096,
        ffmpeg_binary: str = "ffmpeg",
        ffprobe_binary: str = "ffprobe",
        command_timeout_seconds: float = 90,
    ) -> None:
        self.max_image_bytes = max_image_bytes
        self.max_audio_bytes = max_audio_bytes
        self.max_audio_duration_seconds = max_audio_duration_seconds
        self.min_image_dimension = min_image_dimension
        self.max_image_dimension = max_image_dimension
        self.max_image_pixels = max_image_pixels
        self.ffmpeg_binary = ffmpeg_binary
        self.ffprobe_binary = ffprobe_binary
        self.command_timeout_seconds = command_timeout_seconds

    def prepare_image(
        self, *, content: bytes, original_filename: str, destination: Path
    ) -> PreparedAvatarImage:
        del original_filename  # The decoder identifies the actual format.
        self._validate_content(content, self.max_image_bytes, "imagem")
        destination = Path(destination)
        ensure_private_directory(destination.parent)
        source_path: Path | None = None
        prepared_path: Path | None = None
        try:
            source_path = self._write_temporary(destination.parent, content, "upload", ".bin")
            stream = self._probe_image(source_path)
            codec = stream.get("codec_name")
            format_name = stream.get("format_name")
            width = stream.get("width")
            height = stream.get("height")
            if (
                codec not in self.ALLOWED_IMAGE_CODECS
                or (codec, format_name) not in self.ALLOWED_IMAGE_FORMATS
            ):
                raise AvatarMediaValidationError("Formato real da imagem não aceito")
            if not self._valid_dimension(width) or not self._valid_dimension(height):
                raise AvatarMediaValidationError("A imagem possui dimensões inválidas")
            if (
                width < self.min_image_dimension
                or height < self.min_image_dimension
                or width > self.max_image_dimension
                or height > self.max_image_dimension
                or width * height > self.max_image_pixels
            ):
                raise AvatarMediaValidationError(
                    "A imagem possui dimensões fora do limite permitido"
                )

            prepared_path = self._empty_temporary(destination.parent, "prepared", ".png")
            self._run(
                [
                    self.ffmpeg_binary,
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-protocol_whitelist",
                    "file,pipe",
                    "-i",
                    str(source_path),
                    "-map_metadata",
                    "-1",
                    "-frames:v",
                    "1",
                    "-an",
                    "-c:v",
                    "png",
                    "-pix_fmt",
                    "rgb24",
                    str(prepared_path),
                ],
                "Não foi possível normalizar essa imagem",
            )
            normalized = self._probe_image(prepared_path)
            if normalized.get("codec_name") != "png":
                raise AvatarMediaValidationError("A imagem normalizada ficou inválida")
            size_bytes, sha256 = self._file_metadata(prepared_path)
            self._install_private(prepared_path, destination)
            prepared_path = None
            return PreparedAvatarImage(
                path=destination,
                mime_type="image/png",
                size_bytes=size_bytes,
                width=width,
                height=height,
                sha256=sha256,
            )
        finally:
            self._remove(source_path)
            self._remove(prepared_path)

    def prepare_audio(
        self, *, content: bytes, original_filename: str, destination: Path
    ) -> PreparedAvatarAudio:
        suffix = Path(original_filename or "").suffix.lower()
        if suffix not in self.ALLOWED_AUDIO_EXTENSIONS:
            raise AvatarMediaValidationError("Formato de áudio não aceito")
        self._validate_content(content, self.max_audio_bytes, "áudio")
        destination = Path(destination)
        ensure_private_directory(destination.parent)
        source_path: Path | None = None
        prepared_path: Path | None = None
        try:
            source_path = self._write_temporary(destination.parent, content, "upload", suffix)
            self._probe_audio(source_path)
            prepared_path = self._empty_temporary(destination.parent, "prepared", ".wav")
            self._run(
                [
                    self.ffmpeg_binary,
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-y",
                    "-protocol_whitelist",
                    "file,pipe",
                    "-i",
                    str(source_path),
                    "-t",
                    str(self.max_audio_duration_seconds + 0.25),
                    "-vn",
                    "-map",
                    "0:a:0",
                    "-map_metadata",
                    "-1",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-threads",
                    "1",
                    "-c:a",
                    "pcm_s16le",
                    str(prepared_path),
                ],
                "Não foi possível ler esse arquivo de áudio",
            )
            duration, sample_rate, channels = self._wav_metadata(prepared_path)
            if duration < 1 or duration > self.max_audio_duration_seconds:
                raise AvatarMediaValidationError(
                    f"O áudio precisa ter entre 1 e {self.max_audio_duration_seconds:g} segundos"
                )
            size_bytes, sha256 = self._file_metadata(prepared_path)
            self._install_private(prepared_path, destination)
            prepared_path = None
            return PreparedAvatarAudio(
                path=destination,
                mime_type="audio/wav",
                size_bytes=size_bytes,
                duration_seconds=duration,
                sample_rate=sample_rate,
                channels=channels,
                sha256=sha256,
            )
        finally:
            self._remove(source_path)
            self._remove(prepared_path)

    @staticmethod
    def _validate_content(content: bytes, maximum: int, media_name: str) -> None:
        if not content:
            raise AvatarMediaValidationError(f"O arquivo de {media_name} está vazio")
        if len(content) > maximum:
            raise AvatarMediaValidationError(
                f"O arquivo de {media_name} ultrapassa o limite permitido"
            )

    def _probe_image(self, path: Path) -> dict[str, Any]:
        try:
            completed = subprocess.run(
                [
                    self.ffprobe_binary,
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "format=format_name:stream=codec_name,width,height",
                    "-of",
                    "json",
                    "-protocol_whitelist",
                    "file,pipe",
                    str(path),
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=self.command_timeout_seconds,
            )
            payload = json.loads(completed.stdout)
            streams = payload.get("streams")
            if not isinstance(streams, list) or len(streams) != 1:
                raise ValueError
            stream = streams[0]
            media_format = payload.get("format")
            if not isinstance(stream, dict) or not isinstance(media_format, dict):
                raise ValueError
            format_name = media_format.get("format_name")
            if not isinstance(format_name, str):
                raise ValueError
            return {**stream, "format_name": format_name}
        except FileNotFoundError as error:
            raise AvatarMediaValidationError("FFprobe não está instalado") from error
        except (
            subprocess.CalledProcessError,
            subprocess.TimeoutExpired,
            json.JSONDecodeError,
            ValueError,
        ) as error:
            raise AvatarMediaValidationError("Não foi possível ler essa imagem") from error

    def _probe_audio(self, path: Path) -> None:
        try:
            completed = subprocess.run(
                [
                    self.ffprobe_binary,
                    "-v",
                    "error",
                    "-select_streams",
                    "a:0",
                    "-show_entries",
                    "format=format_name:stream=codec_type",
                    "-of",
                    "json",
                    "-protocol_whitelist",
                    "file,pipe",
                    str(path),
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=self.command_timeout_seconds,
            )
            payload = json.loads(completed.stdout)
            streams = payload.get("streams")
            media_format = payload.get("format")
            if (
                not isinstance(streams, list)
                or len(streams) != 1
                or not isinstance(streams[0], dict)
                or streams[0].get("codec_type") != "audio"
                or not isinstance(media_format, dict)
                or media_format.get("format_name") not in self.ALLOWED_AUDIO_FORMATS
            ):
                raise ValueError
        except FileNotFoundError as error:
            raise AvatarMediaValidationError("FFprobe não está instalado") from error
        except (
            subprocess.CalledProcessError,
            subprocess.TimeoutExpired,
            json.JSONDecodeError,
            ValueError,
        ) as error:
            raise AvatarMediaValidationError(
                "Não foi possível ler esse arquivo de áudio"
            ) from error

    def _run(self, command: list[str], safe_message: str) -> None:
        try:
            subprocess.run(
                command,
                check=True,
                capture_output=True,
                timeout=self.command_timeout_seconds,
            )
        except FileNotFoundError as error:
            raise AvatarMediaValidationError("FFmpeg não está instalado") from error
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            raise AvatarMediaValidationError(safe_message) from error

    @staticmethod
    def _wav_metadata(path: Path) -> tuple[float, int, int]:
        try:
            with wave.open(str(path), "rb") as stream:
                sample_rate = stream.getframerate()
                channels = stream.getnchannels()
                duration = stream.getnframes() / sample_rate
            if sample_rate != 16_000 or channels != 1:
                raise ValueError
            return duration, sample_rate, channels
        except (wave.Error, ZeroDivisionError, ValueError) as error:
            raise AvatarMediaValidationError("O áudio normalizado ficou inválido") from error

    @staticmethod
    def _valid_dimension(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value > 0

    @staticmethod
    def _write_temporary(parent: Path, content: bytes, kind: str, suffix: str) -> Path:
        path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=parent, prefix=f"avatar-{kind}-", suffix=suffix, delete=False
            ) as stream:
                path = Path(stream.name)
                stream.write(content)
            return path
        except BaseException:
            if path is not None:
                path.unlink(missing_ok=True)
            raise

    @staticmethod
    def _empty_temporary(parent: Path, kind: str, suffix: str) -> Path:
        with tempfile.NamedTemporaryFile(
            dir=parent, prefix=f"avatar-{kind}-", suffix=suffix, delete=False
        ) as stream:
            return Path(stream.name)

    @staticmethod
    def _file_metadata(path: Path) -> tuple[int, str]:
        size_bytes = 0
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                size_bytes += len(chunk)
                digest.update(chunk)
        return size_bytes, digest.hexdigest()

    @staticmethod
    def _install_private(source: Path, destination: Path) -> None:
        if os.name == "posix":
            os.chmod(source, 0o600)
        source.replace(destination)
        if os.name == "posix":
            os.chmod(destination, 0o600)

    @staticmethod
    def _remove(path: Path | None) -> None:
        if path is not None:
            path.unlink(missing_ok=True)

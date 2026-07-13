"""HTTP-only adapter for an isolated internal LongCat avatar service."""

import asyncio
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Callable
from math import isfinite
from pathlib import Path
from typing import Any

import httpx

from myvoice.avatar.domain import AvatarStatus
from myvoice.avatar.provider import (
    AvatarProviderError,
    AvatarProviderInput,
    ProviderArtifact,
    ProviderHealth,
    ProviderJob,
    ProviderJobStatus,
)
from myvoice.config import ensure_private_directory

_SAFE_JOB_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
# Container timestamps can differ slightly from the requested audio duration.
_DURATION_TOLERANCE_SECONDS = 0.25
_HTTP_STATUS_ERROR_CODES = {
    403: "AVATAR_JOB_FORBIDDEN",
    404: "AVATAR_JOB_NOT_FOUND",
    429: "AVATAR_QUOTA_EXCEEDED",
}
_REMOTE_ERROR_MESSAGES = {
    "AVATAR_IMAGE_INVALID": "A imagem enviada não é compatível com a geração.",
    "AVATAR_FACE_NOT_FOUND": "Não foi possível identificar um rosto adequado na imagem.",
    "AVATAR_MULTIPLE_FACES": "A imagem deve conter apenas um rosto.",
    "AVATAR_AUDIO_INVALID": "O áudio enviado não é compatível com a geração.",
    "AVATAR_AUDIO_TOO_LONG": "O áudio ultrapassa a duração permitida.",
    "AVATAR_DURATION_UNSUPPORTED": "A duração solicitada não é suportada.",
    "AVATAR_PROVIDER_UNAVAILABLE": "O serviço de avatar está indisponível.",
    "AVATAR_PROVIDER_TIMEOUT": "A geração excedeu o tempo limite.",
    "AVATAR_GPU_OUT_OF_MEMORY": "A geração excedeu a capacidade disponível da GPU.",
    "AVATAR_GENERATION_FAILED": "Não foi possível gerar o vídeo de avatar.",
    "AVATAR_ENCODING_FAILED": "Não foi possível finalizar o vídeo gerado.",
    "AVATAR_STORAGE_FAILED": "Não foi possível armazenar o vídeo gerado.",
    "AVATAR_JOB_NOT_FOUND": "A geração de avatar não foi encontrada.",
    "AVATAR_JOB_FORBIDDEN": "A geração de avatar não está disponível para este acesso.",
    "AVATAR_QUOTA_EXCEEDED": "O limite de gerações de avatar foi atingido.",
    "AVATAR_JOB_CANCELLED": "A geração foi cancelada.",
}


class LongCatAvatarProvider:
    def __init__(
        self,
        *,
        service_url: str,
        api_key: str,
        max_output_bytes: int = 100 * 1024 * 1024,
        timeout_seconds: float = 600,
        client: httpx.Client | None = None,
        ffprobe_binary: str = "ffprobe",
        ffmpeg_binary: str = "ffmpeg",
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        probe_timeout_seconds: float = 30,
        max_duration_seconds: float = 15,
    ) -> None:
        self.max_output_bytes = max_output_bytes
        self.timeout_seconds = timeout_seconds
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self.ffprobe_binary = ffprobe_binary
        self.ffmpeg_binary = ffmpeg_binary
        self.runner = runner
        self.probe_timeout_seconds = probe_timeout_seconds
        self.max_duration_seconds = max_duration_seconds
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=service_url.rstrip("/"),
            headers=self._headers,
            timeout=httpx.Timeout(timeout_seconds, connect=10),
            follow_redirects=False,
        )

    async def create_job(
        self,
        input_data: AvatarProviderInput,
        *,
        idempotency_key: str,
        timeout_seconds: float | None = None,
    ) -> ProviderJob:
        return await asyncio.to_thread(
            self._create_job, input_data, idempotency_key, timeout_seconds
        )

    def _create_job(
        self,
        input_data: AvatarProviderInput,
        idempotency_key: str,
        timeout_seconds: float | None,
    ) -> ProviderJob:
        if not idempotency_key:
            raise AvatarProviderError("AVATAR_IDEMPOTENCY_REQUIRED", "Idempotency key ausente")
        try:
            with (
                input_data.image_path.open("rb") as image,
                input_data.audio_path.open("rb") as audio,
            ):
                response = self._client.post(
                    "/v1/generations",
                    headers={**self._headers, "Idempotency-Key": idempotency_key},
                    files={
                        "image": (input_data.image_path.name, image, "image/png"),
                        "audio": (input_data.audio_path.name, audio, "audio/wav"),
                    },
                    data={
                        "generation_id": input_data.generation_id,
                        "prompt": input_data.prompt or "",
                        "negative_prompt": input_data.negative_prompt or "",
                        "resolution": input_data.resolution,
                        "aspect_ratio": input_data.aspect_ratio,
                        "seed": "" if input_data.seed is None else str(input_data.seed),
                    },
                    timeout=_operation_timeout(timeout_seconds, default=self.timeout_seconds),
                )
        except httpx.HTTPError as error:
            raise self._network_error(error) from error
        except OSError as error:
            raise AvatarProviderError(
                "AVATAR_INPUT_UNAVAILABLE", "Não foi possível ler a mídia preparada"
            ) from error
        response = self._accepted(response, {200, 201, 202})
        status = self._parse_status(response)
        return ProviderJob(id=status.id, status=status.status)

    async def get_job_status(
        self, job_id: str, *, timeout_seconds: float | None = None
    ) -> ProviderJobStatus:
        return await asyncio.to_thread(self._get_job_status, job_id, timeout_seconds)

    def _get_job_status(self, job_id: str, timeout_seconds: float | None) -> ProviderJobStatus:
        safe_id = self._job_id(job_id)
        response = self._request(
            "GET", f"/v1/generations/{safe_id}", timeout_seconds=timeout_seconds
        )
        return self._parse_status(self._accepted(response, {200}), expected_id=safe_id)

    async def cancel_job(self, job_id: str, *, timeout_seconds: float | None = None) -> None:
        await asyncio.to_thread(self._cancel_job, job_id, timeout_seconds)

    def _cancel_job(self, job_id: str, timeout_seconds: float | None) -> None:
        safe_id = self._job_id(job_id)
        response = self._request(
            "POST",
            f"/v1/generations/{safe_id}/cancel",
            timeout_seconds=timeout_seconds,
        )
        self._parse_status(self._accepted(response, {200, 202}), expected_id=safe_id)

    async def health_check(self) -> ProviderHealth:
        return await asyncio.to_thread(self._health_check)

    def _health_check(self) -> ProviderHealth:
        try:
            response = self._request("GET", "/health", timeout_seconds=None)
            response = self._accepted(response, {200})
            payload = self._json_object(response)
            healthy = payload.get("healthy") is True or payload.get("status") == "ok"
            return ProviderHealth(
                healthy=healthy, message=None if healthy else "Serviço não pronto"
            )
        except AvatarProviderError as error:
            return ProviderHealth(healthy=False, message=error.message)

    async def aclose(self) -> None:
        if self._owns_client:
            await asyncio.to_thread(self._client.close)

    async def materialize_result(
        self,
        job_id: str,
        destination: Path,
        *,
        timeout_seconds: float | None = None,
    ) -> ProviderArtifact:
        return await asyncio.to_thread(
            self._materialize_result, job_id, destination, timeout_seconds
        )

    def _materialize_result(
        self, job_id: str, destination: Path, timeout_seconds: float | None
    ) -> ProviderArtifact:
        safe_id = self._job_id(job_id)
        deadline = time.monotonic() + _operation_timeout(
            timeout_seconds, default=self.timeout_seconds
        )
        destination = Path(destination)
        ensure_private_directory(destination.parent)
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=destination.parent, prefix="avatar-download-", suffix=".mp4", delete=False
            ) as output:
                temporary = Path(output.name)
                try:
                    with self._client.stream(
                        "GET",
                        f"/v1/generations/{safe_id}/video",
                        headers=self._headers,
                        timeout=_remaining_seconds(deadline),
                    ) as response:
                        self._accepted(response, {200})
                        content_type = response.headers.get("content-type", "").split(";", 1)[0]
                        if content_type != "video/mp4":
                            raise AvatarProviderError(
                                "AVATAR_PROVIDER_RESPONSE_INVALID",
                                "O serviço de avatar retornou um resultado inválido",
                            )
                        declared = response.headers.get("content-length")
                        if (
                            declared is not None
                            and self._safe_int(declared) > self.max_output_bytes
                        ):
                            raise self._output_too_large()
                        size = 0
                        digest = hashlib.sha256()
                        for chunk in response.iter_bytes():
                            _remaining_seconds(deadline)
                            size += len(chunk)
                            if size > self.max_output_bytes:
                                raise self._output_too_large()
                            output.write(chunk)
                            digest.update(chunk)
                except httpx.HTTPError as error:
                    raise self._network_error(error) from error
            if size == 0:
                raise AvatarProviderError(
                    "AVATAR_PROVIDER_RESPONSE_INVALID",
                    "O serviço de avatar retornou um vídeo vazio",
                )
            self._validate_downloaded_video(temporary, timeout_seconds=_remaining_seconds(deadline))
            if os.name == "posix":
                os.chmod(temporary, 0o600)
            temporary.replace(destination)
            temporary = None
            if os.name == "posix":
                os.chmod(destination, 0o600)
            return ProviderArtifact(destination, "video/mp4", size, digest.hexdigest())
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _request(self, method: str, path: str, *, timeout_seconds: float | None) -> httpx.Response:
        try:
            return self._client.request(
                method,
                path,
                headers=self._headers,
                timeout=_operation_timeout(timeout_seconds, default=self.timeout_seconds),
            )
        except httpx.HTTPError as error:
            raise self._network_error(error) from error

    @staticmethod
    def _accepted(response: httpx.Response, accepted: set[int]) -> httpx.Response:
        if response.status_code not in accepted:
            code = _HTTP_STATUS_ERROR_CODES.get(
                response.status_code,
                (
                    "AVATAR_PROVIDER_TIMEOUT"
                    if response.status_code in {408, 504}
                    else "AVATAR_PROVIDER_UNAVAILABLE"
                ),
            )
            raise AvatarProviderError(code, _REMOTE_ERROR_MESSAGES[code])
        return response

    def _parse_status(
        self, response: httpx.Response, *, expected_id: str | None = None
    ) -> ProviderJobStatus:
        payload = self._json_object(response)
        job_id = payload.get("id")
        raw_status = payload.get("status")
        if not isinstance(job_id, str) or not _SAFE_JOB_ID.fullmatch(job_id):
            raise self._invalid_response()
        if expected_id is not None and job_id != expected_id:
            raise self._invalid_response()
        try:
            status = AvatarStatus(raw_status)
        except (TypeError, ValueError) as error:
            raise self._invalid_response() from error
        progress = payload.get("progress")
        if progress is not None and (
            isinstance(progress, bool) or not isinstance(progress, int) or not 0 <= progress <= 100
        ):
            raise self._invalid_response()
        error_code = payload.get("error_code")
        if error_code is not None and not isinstance(error_code, str):
            raise self._invalid_response()
        if status is AvatarStatus.FAILED and (
            not isinstance(error_code, str) or not error_code.strip()
        ):
            raise self._invalid_response()
        if status is AvatarStatus.FAILED:
            error_code = (
                error_code if error_code in _REMOTE_ERROR_MESSAGES else "AVATAR_GENERATION_FAILED"
            )
            error_message = _REMOTE_ERROR_MESSAGES[error_code]
        else:
            error_code = None
            error_message = None
        return ProviderJobStatus(job_id, status, progress, error_code, error_message)

    def _validate_downloaded_video(
        self, path: Path, *, timeout_seconds: float | None = None
    ) -> None:
        deadline = time.monotonic() + min(
            self.probe_timeout_seconds,
            _operation_timeout(timeout_seconds, default=self.probe_timeout_seconds),
        )
        command = [
            self.ffprobe_binary,
            "-v",
            "error",
            "-show_entries",
            "format=format_name,duration:stream=index,codec_type,codec_name,width,height",
            "-of",
            "json",
            "-protocol_whitelist",
            "file,pipe",
            str(path),
        ]
        try:
            completed = self.runner(
                command,
                check=True,
                capture_output=True,
                text=True,
                timeout=_remaining_seconds(deadline),
            )
            payload = json.loads(completed.stdout)
            media_format = payload.get("format")
            streams = payload.get("streams")
            if not isinstance(media_format, dict) or not isinstance(streams, list):
                raise ValueError
            format_name = media_format.get("format_name")
            if not isinstance(format_name, str) or "mp4" not in format_name.split(","):
                raise ValueError
            duration = float(media_format.get("duration"))
            if (
                not isfinite(duration)
                or duration <= 0
                or duration > self.max_duration_seconds + _DURATION_TOLERANCE_SECONDS
            ):
                raise ValueError
            if not streams or not all(isinstance(stream, dict) for stream in streams):
                raise ValueError
            videos = [stream for stream in streams if stream.get("codec_type") == "video"]
            audios = [stream for stream in streams if stream.get("codec_type") == "audio"]
            video = videos[0] if len(videos) == 1 else None
            if (
                len(streams) != 2
                or video is None
                or len(audios) != 1
                or video.get("codec_name") != "h264"
                or audios[0].get("codec_name") != "aac"
                or not self._valid_video_dimension(video.get("width"))
                or not self._valid_video_dimension(video.get("height"))
            ):
                raise ValueError
            try:
                self.runner(
                    [
                        self.ffmpeg_binary,
                        "-v",
                        "error",
                        "-xerror",
                        "-protocol_whitelist",
                        "file,pipe",
                        "-i",
                        str(path),
                        "-map",
                        "0:v:0",
                        "-map",
                        "0:a:0",
                        "-f",
                        "null",
                        "-",
                    ],
                    check=True,
                    capture_output=True,
                    timeout=_remaining_seconds(deadline),
                )
            except FileNotFoundError as error:
                raise AvatarProviderError(
                    "AVATAR_PROVIDER_UNAVAILABLE", "FFmpeg não está instalado"
                ) from error
        except subprocess.TimeoutExpired as error:
            raise AvatarProviderError(
                "AVATAR_PROVIDER_TIMEOUT", "A validação do vídeo excedeu o tempo limite"
            ) from error
        except FileNotFoundError as error:
            raise AvatarProviderError(
                "AVATAR_PROVIDER_UNAVAILABLE", "FFprobe não está instalado"
            ) from error
        except (
            subprocess.CalledProcessError,
            json.JSONDecodeError,
            AttributeError,
            TypeError,
            ValueError,
        ) as error:
            raise self._invalid_response() from error

    @staticmethod
    def _valid_video_dimension(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 4096

    @staticmethod
    def _json_object(response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except (json.JSONDecodeError, ValueError) as error:
            raise LongCatAvatarProvider._invalid_response() from error
        if not isinstance(payload, dict):
            raise LongCatAvatarProvider._invalid_response()
        return payload

    @staticmethod
    def _job_id(job_id: str) -> str:
        if not isinstance(job_id, str) or not _SAFE_JOB_ID.fullmatch(job_id):
            raise AvatarProviderError("AVATAR_JOB_NOT_FOUND", "Job de avatar não encontrado")
        return job_id

    @staticmethod
    def _safe_int(value: str) -> int:
        try:
            number = int(value)
        except ValueError as error:
            raise LongCatAvatarProvider._invalid_response() from error
        if number < 0:
            raise LongCatAvatarProvider._invalid_response()
        return number

    @staticmethod
    def _invalid_response() -> AvatarProviderError:
        return AvatarProviderError(
            "AVATAR_PROVIDER_RESPONSE_INVALID",
            "O serviço de avatar retornou uma resposta inválida",
        )

    @staticmethod
    def _output_too_large() -> AvatarProviderError:
        return AvatarProviderError(
            "AVATAR_OUTPUT_TOO_LARGE", "O vídeo retornado ultrapassa o limite permitido"
        )

    @staticmethod
    def _network_error(error: httpx.HTTPError) -> AvatarProviderError:
        code = (
            "AVATAR_PROVIDER_TIMEOUT"
            if isinstance(error, httpx.TimeoutException)
            else "AVATAR_PROVIDER_UNAVAILABLE"
        )
        return AvatarProviderError(code, "O serviço de avatar está indisponível")


def _operation_timeout(timeout_seconds: float | None, *, default: float) -> float:
    timeout = default if timeout_seconds is None else min(default, timeout_seconds)
    if timeout <= 0:
        raise AvatarProviderError(
            "AVATAR_PROVIDER_TIMEOUT", "A operação do provider excedeu o tempo limite"
        )
    return timeout


def _remaining_seconds(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise AvatarProviderError(
            "AVATAR_PROVIDER_TIMEOUT", "A operação do provider excedeu o tempo limite"
        )
    return remaining

"""Loopback-only HTTP routes for avatar generation."""

from collections.abc import Callable
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse

from myvoice.avatar.service import AvatarService, AvatarServiceError

_LOCAL_CLIENTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})
_LOCAL_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testserver"})


def create_avatar_router(
    *, service: AvatarService, max_image_bytes: int, max_audio_bytes: int
) -> APIRouter:
    router = APIRouter(
        prefix="/api/avatar-generations",
        dependencies=[Depends(_require_local_client)],
    )

    @router.post("", status_code=202)
    def create_generation(
        image: Annotated[UploadFile, File()],
        audio: Annotated[UploadFile, File()],
        consent: Annotated[bool, Form()],
        prompt: Annotated[str | None, Form()] = None,
        resolution: Annotated[str, Form()] = "720p",
        aspect_ratio: Annotated[str, Form()] = "16:9",
        seed: Annotated[int | None, Form()] = None,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> dict[str, Any]:
        image_content = image.file.read(max_image_bytes + 1)
        audio_content = audio.file.read(max_audio_bytes + 1)
        return _call(
            service.create,
            image_content=image_content,
            image_filename=image.filename or "image",
            audio_content=audio_content,
            audio_filename=audio.filename or "audio",
            consent=consent,
            prompt=prompt,
            resolution=resolution,
            aspect_ratio=aspect_ratio,
            seed=seed,
            idempotency_key=idempotency_key,
        )

    @router.get("")
    def list_generations(limit: int = 25) -> list[dict[str, Any]]:
        return _call(service.list, limit=max(1, min(limit, 100)))

    @router.get("/{generation_id}")
    def get_generation(generation_id: str) -> dict[str, Any]:
        return _call(service.get, generation_id)

    @router.get("/{generation_id}/logs")
    def list_logs(generation_id: str, limit: int = 100) -> list[dict[str, Any]]:
        return _call(service.logs, generation_id, limit=max(1, min(limit, 250)))

    @router.get("/{generation_id}/video")
    def get_video(generation_id: str) -> FileResponse:
        path = _call(service.video_path, generation_id)
        return FileResponse(
            path,
            media_type="video/mp4",
            filename=f"avatar-{generation_id}.mp4",
        )

    @router.post("/{generation_id}/cancel")
    def cancel_generation(generation_id: str) -> dict[str, Any]:
        return _call(service.cancel, generation_id)

    @router.post("/{generation_id}/retry", status_code=202)
    def retry_generation(generation_id: str) -> dict[str, Any]:
        return _call(service.retry, generation_id)

    @router.delete("/{generation_id}", status_code=204)
    def delete_generation(generation_id: str) -> Response:
        _call(service.delete, generation_id)
        return Response(status_code=204)

    return router


def _require_local_client(request: Request) -> None:
    host = request.client.host if request.client is not None else None
    request_host = request.url.hostname
    if host not in _LOCAL_CLIENTS or request_host not in _LOCAL_HOSTS:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "AVATAR_JOB_FORBIDDEN",
                "message": "A geração de avatar está disponível somente localmente.",
            },
        )


def _call(function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    try:
        return function(*args, **kwargs)
    except AvatarServiceError as error:
        raise HTTPException(
            status_code=error.status_code,
            detail={"code": error.code, "message": error.message},
        ) from error

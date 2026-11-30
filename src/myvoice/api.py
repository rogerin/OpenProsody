"""FastAPI application and local REST contract."""

import asyncio
import logging
import shutil
import sqlite3
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile, status
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from myvoice.audio import AudioProcessor
from myvoice.avatar.body_limit import AvatarBodyLimitMiddleware
from myvoice.avatar.media import AvatarMediaProcessor
from myvoice.avatar.provider import create_avatar_provider
from myvoice.avatar.router import create_avatar_router
from myvoice.avatar.service import ASPECT_RATIOS, RESOLUTIONS, AvatarService
from myvoice.avatar.store import AvatarStore
from myvoice.avatar.worker import AvatarQueue, AvatarRunner
from myvoice.config import Settings, ensure_private_directory
from myvoice.deepseek import DeepSeekAdapter, RegionalAdaptationError
from myvoice.engine import OmniVoiceEngine
from myvoice.lock import LocalProcessLock
from myvoice.regional import NORTHEAST_STATES
from myvoice.store import SQLiteStore
from myvoice.worker import SynthesisQueue, SynthesisRunner

_LOGGER = logging.getLogger(__name__)


class AdaptationRequest(BaseModel):
    state_code: str = Field(min_length=2, max_length=2)
    text: str = Field(min_length=1, max_length=2000)


class SynthesisRequest(BaseModel):
    voice_id: str = Field(min_length=1, max_length=100)
    adaptation_id: str | None = Field(default=None, max_length=100)
    state_code: str | None = Field(default=None, min_length=2, max_length=2)
    original_text: str = Field(min_length=1, max_length=4000)
    spoken_text: str = Field(min_length=1, max_length=4000)
    speed: float = Field(default=1.0, ge=0.7, le=1.3)
    steps: Literal[16, 32] = 32


def create_app(
    *,
    settings: Settings | None = None,
    regional_adapter: Any | None = None,
    audio_processor: AudioProcessor | None = None,
    engine: Any | None = None,
    synthesis_queue: Any | None = None,
    avatar_provider: Any | None = None,
    avatar_media: AvatarMediaProcessor | None = None,
    avatar_queue: Any | None = None,
    avatar_clock: Callable[[], datetime] | None = None,
    avatar_cleanup_interval_seconds: float = 60,
) -> FastAPI:
    app_settings = settings or Settings.from_env()
    if avatar_cleanup_interval_seconds <= 0:
        raise ValueError("avatar_cleanup_interval_seconds deve ser positivo")
    ensure_private_directory(app_settings.data_dir)
    ensure_private_directory(app_settings.voices_dir)
    ensure_private_directory(app_settings.outputs_dir)

    store = SQLiteStore(app_settings.database_path)
    store.initialize()
    owns_regional_adapter = regional_adapter is None
    adapter = regional_adapter or DeepSeekAdapter(
        api_key=app_settings.deepseek_api_key,
        base_url=app_settings.deepseek_base_url,
        model=app_settings.deepseek_model,
    )
    processor = audio_processor or AudioProcessor(max_upload_bytes=app_settings.max_upload_bytes)
    voice_engine = engine or OmniVoiceEngine(
        model_id=app_settings.omnivoice_model,
        device=app_settings.device,
    )
    runner = SynthesisRunner(
        store=store,
        engine=voice_engine,
        output_dir=app_settings.outputs_dir,
    )
    queue = synthesis_queue or SynthesisQueue(store=store, runner=runner)
    configured_avatar_provider = None
    configured_avatar_queue = None
    avatar_service = None
    avatar_store = None
    avatar_aspect_ratios = ("16:9",) if app_settings.avatar_provider == "longcat" else ASPECT_RATIOS
    avatar_seed_supported = app_settings.avatar_provider != "longcat"
    if app_settings.avatar_video_enabled:
        ensure_private_directory(app_settings.avatar_inputs_dir)
        ensure_private_directory(app_settings.avatar_outputs_dir)
        avatar_store = AvatarStore(app_settings.database_path)
        avatar_store.initialize()
        configured_avatar_provider = avatar_provider or create_avatar_provider(app_settings)
        configured_avatar_media = avatar_media or AvatarMediaProcessor(
            max_image_bytes=app_settings.avatar_max_image_bytes,
            max_audio_bytes=app_settings.avatar_max_audio_bytes,
            max_audio_duration_seconds=app_settings.avatar_max_duration_seconds,
        )
        avatar_runner = AvatarRunner(
            store=avatar_store,
            provider=configured_avatar_provider,
            output_dir=app_settings.avatar_outputs_dir,
            timeout_seconds=app_settings.avatar_job_timeout_seconds,
            poll_interval_seconds=app_settings.avatar_poll_interval_seconds,
        )
        configured_avatar_queue = avatar_queue or AvatarQueue(
            store=avatar_store, runner=avatar_runner
        )
        avatar_service = AvatarService(
            store=avatar_store,
            media=configured_avatar_media,
            queue=configured_avatar_queue,
            provider_name=app_settings.avatar_provider,
            inputs_dir=app_settings.avatar_inputs_dir,
            outputs_dir=app_settings.avatar_outputs_dir,
            max_active_jobs=app_settings.avatar_max_active_jobs,
            retention_days=app_settings.avatar_retention_days,
            clock=avatar_clock,
            allowed_aspect_ratios=avatar_aspect_ratios,
            seed_supported=avatar_seed_supported,
        )
    process_lock = LocalProcessLock(app_settings.data_dir / ".worker.lock")

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        process_lock.acquire()
        queue_started = False
        avatar_queue_started = False
        cleanup_stop = asyncio.Event()
        cleanup_task: asyncio.Task[None] | None = None
        try:
            queue.start()
            queue_started = True
            if configured_avatar_queue is not None:
                configured_avatar_queue.start()
                avatar_queue_started = True
            if avatar_service is not None:
                await _safe_avatar_cleanup(avatar_service, initial=True)
                cleanup_task = asyncio.create_task(
                    _run_avatar_cleanup(
                        avatar_service,
                        cleanup_stop,
                        avatar_cleanup_interval_seconds,
                    )
                )
            yield
        finally:
            cleanup_stop.set()
            if cleanup_task is not None:
                try:
                    await cleanup_task
                except Exception:
                    _LOGGER.error(
                        "O janitor de avatar falhou durante o encerramento; "
                        "recursos continuarão sendo liberados."
                    )
            if avatar_queue_started:
                try:
                    configured_avatar_queue.shutdown()
                except Exception:
                    _LOGGER.error(
                        "A fila de avatar falhou ao encerrar; os demais recursos "
                        "continuarão sendo liberados."
                    )
            if configured_avatar_provider is not None:
                try:
                    await configured_avatar_provider.aclose()
                except Exception:
                    _LOGGER.error(
                        "O provider de avatar falhou ao encerrar; os demais recursos "
                        "continuarão sendo liberados."
                    )
            if queue_started:
                try:
                    queue.shutdown()
                except Exception:
                    _LOGGER.error(
                        "A fila de síntese falhou ao encerrar; o lock ainda será liberado."
                    )
            close_adapter = getattr(adapter, "close", None)
            if owns_regional_adapter and callable(close_adapter):
                try:
                    close_adapter()
                except Exception:
                    _LOGGER.error(
                        "O adaptador regional falhou ao encerrar; o lock ainda será liberado."
                    )
            try:
                process_lock.release()
            except Exception:
                _LOGGER.error("O lock local falhou ao ser liberado durante o encerramento.")

    app = FastAPI(
        title="MeuSotaque",
        summary="Voz clonada local com vocabulário regional do Nordeste",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=list(app_settings.trusted_hosts),
    )
    if app_settings.avatar_video_enabled:
        app.add_middleware(
            AvatarBodyLimitMiddleware,
            max_body_bytes=(
                app_settings.avatar_max_image_bytes
                + app_settings.avatar_max_audio_bytes
                + 64 * 1024
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> Response:
        if request.url.path.startswith("/api/avatar-generations"):
            return JSONResponse(
                status_code=422,
                content={
                    "detail": {
                        "code": "AVATAR_REQUEST_INVALID",
                        "message": "A solicitação de avatar possui campos inválidos.",
                    }
                },
            )
        return await request_validation_exception_handler(request, exc)

    @app.middleware("http")
    async def protect_local_api(request: Request, call_next: Any) -> Response:
        origin = request.headers.get("origin")
        if origin and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin_parts = urlsplit(origin)
            expected_origin = f"{request.url.scheme}://{request.headers.get('host', '')}"
            actual_origin = f"{origin_parts.scheme}://{origin_parts.netloc}"
            if actual_origin != expected_origin:
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Origem da requisição não autorizada"},
                )
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    app.state.settings = app_settings
    app.state.store = store
    app.state.regional_adapter = adapter
    app.state.audio_processor = processor
    app.state.engine = voice_engine
    app.state.synthesis_queue = queue
    if avatar_store is not None:
        app.state.avatar_store = avatar_store
        app.state.avatar_provider = configured_avatar_provider
        app.state.avatar_queue = configured_avatar_queue
        app.state.avatar_service = avatar_service

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "storage": "sqlite"}

    @app.get("/api/capabilities")
    def capabilities() -> dict[str, Any]:
        return {
            "states": NORTHEAST_STATES,
            "deepseek": {
                "available": bool(adapter.available),
                "model": adapter.model,
                "sends": "text-only",
            },
            "omnivoice": {
                "model": app_settings.omnivoice_model,
                "device": getattr(voice_engine, "device", app_settings.device),
                "loaded": bool(getattr(voice_engine, "loaded", False)),
                "language": "pt",
            },
            "reference_audio": {
                "min_seconds": processor.min_duration,
                "recommended_seconds": "3-10",
                "max_seconds": processor.max_duration,
                "max_upload_bytes": processor.max_upload_bytes,
            },
            "avatar_video": {
                "enabled": app_settings.avatar_video_enabled,
                "provider": app_settings.avatar_provider,
                "mock": app_settings.avatar_provider == "mock",
                "access_mode": app_settings.avatar_access_mode,
                "options": {
                    "resolutions": list(RESOLUTIONS),
                    "aspect_ratios": list(avatar_aspect_ratios),
                    "seed_supported": avatar_seed_supported,
                },
                "limits": {
                    "max_image_bytes": app_settings.avatar_max_image_bytes,
                    "max_audio_bytes": app_settings.avatar_max_audio_bytes,
                    "max_duration_seconds": app_settings.avatar_max_duration_seconds,
                    "max_active_jobs": app_settings.avatar_max_active_jobs,
                },
            },
        }

    if avatar_service is not None:
        app.include_router(
            create_avatar_router(
                service=avatar_service,
                max_image_bytes=app_settings.avatar_max_image_bytes,
                max_audio_bytes=app_settings.avatar_max_audio_bytes,
            )
        )

    @app.post("/api/voices", status_code=status.HTTP_201_CREATED)
    def create_voice(
        name: Annotated[str, Form()],
        transcript: Annotated[str, Form()],
        consent: Annotated[bool, Form()],
        audio: Annotated[UploadFile, File()],
    ) -> dict[str, Any]:
        clean_name = name.strip()
        clean_transcript = transcript.strip()
        if not consent:
            raise HTTPException(
                status_code=400,
                detail="É preciso confirmar o consentimento do dono da voz",
            )
        if not clean_name or len(clean_name) > 80:
            raise HTTPException(status_code=422, detail="Dê um nome de até 80 caracteres")
        if not clean_transcript or len(clean_transcript) > 1000:
            raise HTTPException(
                status_code=422,
                detail="Informe a transcrição exata da gravação (até 1000 caracteres)",
            )

        content = audio.file.read(app_settings.max_upload_bytes + 1)
        voice_directory = app_settings.voices_dir / uuid4().hex
        try:
            prepared = processor.prepare(
                content=content,
                original_filename=audio.filename or "audio",
                destination=voice_directory / "reference.wav",
            )
            voice = store.create_voice(
                name=clean_name,
                transcript=clean_transcript,
                reference_path=str(prepared.path),
                reference_sha256=prepared.sha256,
                duration_seconds=prepared.duration_seconds,
            )
        except Exception as exc:
            shutil.rmtree(voice_directory, ignore_errors=True)
            from myvoice.audio import AudioValidationError

            if isinstance(exc, AudioValidationError):
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            raise
        return _public_voice(voice)

    @app.get("/api/voices")
    def list_voices() -> list[dict[str, Any]]:
        return [_public_voice(voice) for voice in store.list_voices()]

    @app.get("/api/voices/{voice_id}")
    def get_voice(voice_id: str) -> dict[str, Any]:
        voice = store.get_voice(voice_id)
        if voice is None:
            raise HTTPException(status_code=404, detail="Voz não encontrada")
        return _public_voice(voice)

    @app.delete("/api/voices/{voice_id}", status_code=status.HTTP_204_NO_CONTENT)
    def delete_voice(voice_id: str) -> Response:
        voice = store.get_voice(voice_id)
        if voice is None:
            raise HTTPException(status_code=404, detail="Voz não encontrada")
        if store.has_active_syntheses_for_voice(voice_id):
            raise HTTPException(
                status_code=409,
                detail="Espere a fila desta voz terminar antes de excluir",
            )
        voice_syntheses = store.list_syntheses_for_voice(voice_id)
        synthesis_outputs = [item["output_path"] for item in voice_syntheses if item["output_path"]]
        if not store.delete_voice(voice_id):
            raise HTTPException(
                status_code=409,
                detail=(
                    "A voz recebeu uma nova leitura na fila; "
                    "tente excluir novamente quando ela terminar"
                ),
            )
        reference_path = Path(voice["reference_path"]).resolve()
        voices_root = app_settings.voices_dir.resolve()
        if reference_path.is_relative_to(voices_root):
            shutil.rmtree(reference_path.parent, ignore_errors=True)
        outputs_root = app_settings.outputs_dir.resolve()
        for output in synthesis_outputs:
            output_path = Path(output).resolve()
            if output_path.is_relative_to(outputs_root):
                output_path.unlink(missing_ok=True)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.post("/api/adaptations", status_code=status.HTTP_201_CREATED)
    def create_adaptation(request: AdaptationRequest) -> dict[str, Any]:
        state_code = request.state_code.strip().upper()
        original_text = request.text.strip()
        if state_code not in NORTHEAST_STATES:
            raise HTTPException(status_code=422, detail="Estado do Nordeste inválido")
        if not original_text:
            raise HTTPException(status_code=422, detail="Escreva um texto para adaptar")
        if not adapter.available:
            raise HTTPException(
                status_code=503,
                detail="DeepSeek indisponível: configure DEEPSEEK_API_KEY",
            )
        try:
            adapted_text = adapter.adapt(state_code=state_code, text=original_text).strip()
        except RegionalAdaptationError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if not adapted_text or len(adapted_text) > 4000:
            raise HTTPException(status_code=502, detail="O texto adaptado veio inválido")
        return store.create_adaptation(
            state_code=state_code,
            original_text=original_text,
            adapted_text=adapted_text,
            model=adapter.model,
        )

    @app.post("/api/syntheses", status_code=status.HTTP_202_ACCEPTED)
    def create_synthesis(request: SynthesisRequest) -> dict[str, Any]:
        voice = store.get_voice(request.voice_id)
        if voice is None:
            raise HTTPException(status_code=404, detail="Voz não encontrada")
        original_text = request.original_text.strip()
        spoken_text = request.spoken_text.strip()
        if not original_text or not spoken_text:
            raise HTTPException(status_code=422, detail="O texto não pode ficar vazio")
        state_code = request.state_code.strip().upper() if request.state_code else None
        if state_code is not None and state_code not in NORTHEAST_STATES:
            raise HTTPException(status_code=422, detail="Estado do Nordeste inválido")
        if request.adaptation_id is not None:
            adaptation = store.get_adaptation(request.adaptation_id)
            if adaptation is None:
                raise HTTPException(status_code=404, detail="Adaptação não encontrada")
            if state_code is not None and state_code != adaptation["state_code"]:
                raise HTTPException(
                    status_code=422,
                    detail="O estado não corresponde ao texto adaptado",
                )
            if original_text != adaptation["original_text"]:
                raise HTTPException(
                    status_code=422,
                    detail="O texto original não corresponde à adaptação selecionada",
                )
            state_code = adaptation["state_code"]
        try:
            synthesis = store.create_synthesis(
                voice_id=request.voice_id,
                adaptation_id=request.adaptation_id,
                state_code=state_code,
                original_text=original_text,
                spoken_text=spoken_text,
                speed=request.speed,
                steps=request.steps,
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(
                status_code=409,
                detail="A voz foi removida enquanto esta leitura era criada",
            ) from exc
        store.append_synthesis_event(
            synthesis["id"],
            level="info",
            message="A leitura entrou na fila local.",
        )
        queue.submit(synthesis["id"])
        return _public_synthesis(synthesis)

    @app.get("/api/syntheses")
    def list_syntheses(limit: int = 25) -> list[dict[str, Any]]:
        bounded_limit = max(1, min(limit, 100))
        return [
            _public_synthesis(synthesis) for synthesis in store.list_syntheses(limit=bounded_limit)
        ]

    @app.get("/api/syntheses/{synthesis_id}")
    def get_synthesis(synthesis_id: str) -> dict[str, Any]:
        synthesis = store.get_synthesis(synthesis_id)
        if synthesis is None:
            raise HTTPException(status_code=404, detail="Síntese não encontrada")
        return _public_synthesis(synthesis)

    @app.get("/api/syntheses/{synthesis_id}/logs")
    def list_synthesis_logs(synthesis_id: str, limit: int = 100) -> list[dict[str, Any]]:
        if store.get_synthesis(synthesis_id) is None:
            raise HTTPException(status_code=404, detail="Síntese não encontrada")
        return store.list_synthesis_events(synthesis_id, limit=limit)

    @app.get("/api/syntheses/{synthesis_id}/audio")
    def get_synthesis_audio(synthesis_id: str) -> FileResponse:
        synthesis = store.get_synthesis(synthesis_id)
        if synthesis is None:
            raise HTTPException(status_code=404, detail="Síntese não encontrada")
        if synthesis["status"] != "completed" or not synthesis["output_path"]:
            raise HTTPException(status_code=409, detail="O áudio ainda não está pronto")
        output_path = Path(synthesis["output_path"]).resolve()
        if not output_path.is_relative_to(app_settings.outputs_dir.resolve()):
            raise HTTPException(status_code=404, detail="Áudio não encontrado")
        if not output_path.is_file():
            raise HTTPException(status_code=404, detail="Arquivo de áudio não encontrado")
        return FileResponse(
            output_path,
            media_type="audio/wav",
            filename=f"meu-sotaque-{synthesis_id}.wav",
        )

    static_directory = Path(__file__).parent / "static"

    @app.get("/", include_in_schema=False)
    def studio() -> FileResponse:
        return FileResponse(
            static_directory / "index.html",
            media_type="text/html",
            headers={
                "Content-Security-Policy": (
                    "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; "
                    "form-action 'self'; object-src 'none'; img-src 'self' data: blob:; "
                    "media-src 'self' blob:; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                    "connect-src 'self'"
                ),
                "Permissions-Policy": "microphone=(self)",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
            },
        )

    app.mount("/static", StaticFiles(directory=static_directory), name="static")

    return app


def _public_voice(voice: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in voice.items()
        if key not in {"reference_path", "reference_sha256"}
    }


def _public_synthesis(synthesis: dict[str, Any]) -> dict[str, Any]:
    public = {key: value for key, value in synthesis.items() if key != "output_path"}
    public["audio_url"] = (
        f"/api/syntheses/{synthesis['id']}/audio"
        if synthesis["status"] == "completed" and synthesis["output_path"]
        else None
    )
    return public


async def _run_avatar_cleanup(
    service: AvatarService, stop: asyncio.Event, interval_seconds: float
) -> None:
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
        except TimeoutError:
            await _safe_avatar_cleanup(service, initial=False)


async def _safe_avatar_cleanup(service: AvatarService, *, initial: bool) -> None:
    try:
        await asyncio.to_thread(service.cleanup_due)
    except Exception:
        stage = "inicial" if initial else "periódica"
        _LOGGER.error(
            "A limpeza %s de avatar falhou; uma nova tentativa será executada.",
            stage,
        )

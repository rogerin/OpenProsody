"""ASGI body limit applied before Starlette parses avatar multipart uploads."""

from typing import Any

from starlette.responses import JSONResponse


class AvatarBodyLimitMiddleware:
    def __init__(self, app: Any, *, max_body_bytes: int) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or not (
            scope.get("method") == "POST" and scope.get("path") == "/api/avatar-generations"
        ):
            await self.app(scope, receive, send)
            return

        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        declared = headers.get(b"content-length")
        if declared is not None:
            try:
                declared_bytes = int(declared)
            except ValueError:
                await self._reject(scope, receive, send)
                return
            if declared_bytes < 0 or declared_bytes > self.max_body_bytes:
                await self._reject(scope, receive, send)
                return

        received_bytes = 0
        messages: list[dict[str, Any]] = []
        while True:
            message = await receive()
            messages.append(message)
            if message.get("type") == "http.request":
                received_bytes += len(message.get("body", b""))
                if received_bytes > self.max_body_bytes:
                    await self._reject(scope, receive, send)
                    return
                if not message.get("more_body", False):
                    break
            elif message.get("type") == "http.disconnect":
                break

        position = 0

        async def replay_receive() -> dict[str, Any]:
            nonlocal position
            if position >= len(messages):
                return {"type": "http.disconnect"}
            message = messages[position]
            position += 1
            return message

        await self.app(scope, replay_receive, send)

    @staticmethod
    async def _reject(scope: dict[str, Any], receive: Any, send: Any) -> None:
        response = JSONResponse(
            status_code=413,
            content={
                "detail": {
                    "code": "AVATAR_UPLOAD_TOO_LARGE",
                    "message": "Os arquivos enviados ultrapassam o limite permitido.",
                }
            },
        )
        await response(scope, receive, send)

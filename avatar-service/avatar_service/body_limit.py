"""Pre-parser request limit for the expensive multipart endpoint."""

from typing import Any

from starlette.responses import JSONResponse


class BodyLimitMiddleware:
    def __init__(self, app: Any, *, maximum: int) -> None:
        self.app = app
        self.maximum = maximum

    async def __call__(self, scope, receive, send) -> None:
        if not (
            scope.get("type") == "http"
            and scope.get("method") == "POST"
            and scope.get("path") == "/v1/generations"
        ):
            await self.app(scope, receive, send)
            return
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        declared = headers.get(b"content-length")
        if declared is not None:
            try:
                if int(declared) < 0 or int(declared) > self.maximum:
                    await self._reject(scope, receive, send)
                    return
            except ValueError:
                await self._reject(scope, receive, send)
                return
        messages = []
        received = 0
        while True:
            message = await receive()
            messages.append(message)
            if message.get("type") == "http.request":
                received += len(message.get("body", b""))
                if received > self.maximum:
                    await self._reject(scope, receive, send)
                    return
                if not message.get("more_body", False):
                    break
            else:
                break
        position = 0

        async def replay():
            nonlocal position
            if position >= len(messages):
                return {"type": "http.disconnect"}
            message = messages[position]
            position += 1
            return message

        await self.app(scope, replay, send)

    @staticmethod
    async def _reject(scope, receive, send) -> None:
        response = JSONResponse(
            status_code=413,
            content={
                "detail": {
                    "code": "AVATAR_UPLOAD_TOO_LARGE",
                    "message": "O upload ultrapassa o limite interno.",
                }
            },
        )
        await response(scope, receive, send)

"""Constant-time Bearer authentication shared by every internal endpoint."""

import hmac
from typing import Any

from fastapi import HTTPException, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.responses import JSONResponse

_BEARER = HTTPBearer(auto_error=False)
_BEARER_DEPENDENCY = Security(_BEARER)


def require_bearer(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = _BEARER_DEPENDENCY,
) -> None:
    supplied = credentials.credentials if credentials is not None else ""
    expected = request.app.state.settings.api_key
    matches = hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))
    if credentials is None or credentials.scheme.lower() != "bearer" or not matches:
        raise HTTPException(
            status_code=401,
            detail={
                "code": "AVATAR_JOB_FORBIDDEN",
                "message": "Credencial interna inválida.",
            },
            headers={"WWW-Authenticate": "Bearer"},
        )


class EarlyBearerMiddleware:
    """Reject unauthenticated generation bodies before multipart buffering."""

    def __init__(self, app: Any, *, api_key: str) -> None:
        self.app = app
        self.api_key = api_key

    async def __call__(self, scope, receive, send) -> None:
        if (
            scope.get("type") == "http"
            and scope.get("method") == "POST"
            and scope.get("path") == "/v1/generations"
        ):
            headers = {key.lower(): value for key, value in scope.get("headers", [])}
            raw = headers.get(b"authorization", b"")
            prefix = b"Bearer "
            supplied = raw[len(prefix) :] if raw.startswith(prefix) else b""
            matches = hmac.compare_digest(supplied, self.api_key.encode("utf-8"))
            if not matches:
                response = JSONResponse(
                    status_code=401,
                    content={
                        "detail": {
                            "code": "AVATAR_JOB_FORBIDDEN",
                            "message": "Credencial interna inválida.",
                        }
                    },
                    headers={"WWW-Authenticate": "Bearer"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)

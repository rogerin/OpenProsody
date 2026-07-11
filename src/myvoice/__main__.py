"""Command-line entry point for the local web application."""

import uvicorn

from myvoice.config import Settings


def main() -> None:
    settings = Settings.from_env()
    if settings.host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("O MeuSotaque roda somente localmente; mantenha MYVOICE_HOST em 127.0.0.1")
    uvicorn.run(
        "myvoice.api:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        reload=False,
    )


if __name__ == "__main__":
    main()

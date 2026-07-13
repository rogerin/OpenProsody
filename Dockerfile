# syntax=docker/dockerfile:1.7
# Coolify production image: Python runtime, FFmpeg and the OmniVoice inference extra.
ARG PYTHON_VERSION=3.12.12
ARG UV_VERSION=0.9.26

FROM ghcr.io/astral-sh/uv:${UV_VERSION} AS uv

FROM python:${PYTHON_VERSION}-slim-bookworm AS builder

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

COPY --from=uv /uv /uvx /bin/

COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra inference --no-install-project

COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra inference --no-editable


FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime

LABEL org.opencontainers.image.title="OpenProsody · MeuSotaque" \
      org.opencontainers.image.description="Clonagem local de voz com OmniVoice e adaptação regional" \
      org.opencontainers.image.source="https://github.com/rogerin/OpenProsody"

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:${PATH}" \
    MYVOICE_DATA_DIR=/data \
    MYVOICE_HOST=0.0.0.0 \
    MYVOICE_PORT=8000 \
    MYVOICE_TRUSTED_HOSTS=* \
    HF_HOME=/data/huggingface \
    XDG_CACHE_HOME=/data/cache \
    HF_HUB_DISABLE_TELEMETRY=1

ENV FORWARDED_ALLOW_IPS=127.0.0.1

WORKDIR /app

RUN apt-get update \
    && apt-get install --no-install-recommends -y ca-certificates ffmpeg libsndfile1 tini \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 meusotaque \
    && useradd --uid 10001 --gid meusotaque --create-home --home-dir /home/meusotaque meusotaque \
    && install --directory --owner=meusotaque --group=meusotaque --mode=0700 /data

COPY --from=builder --chown=meusotaque:meusotaque /app/.venv /app/.venv

USER meusotaque

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3).read()"

ENTRYPOINT ["tini", "--"]
CMD ["uvicorn", "myvoice.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
